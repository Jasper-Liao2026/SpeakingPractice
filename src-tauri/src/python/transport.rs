//! 双向管道按代隔离。读写线程只拥有管道，子进程的退出和回收由宿主负责。
use super::vault::{Request, SandboxVault, Vault};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    collections::{HashMap, VecDeque},
    io::{Read, Write},
    process::{ChildStdin, ChildStdout},
    sync::{mpsc, Arc, Condvar, Mutex},
    thread,
    time::Duration,
};
use tauri::ipc::Channel;
use tokio::sync::oneshot;

const MAX_HEADER: usize = 64 * 1024;
const MAX_BLOCK: usize = 256 * 1024;
const MAX_RESULT: usize = 128 * 1024 * 1024;
const VAULT_START: u32 = 1 << 31;
const OFFLINE: &str = "后端连接已断开，请刷新后核对历史记录。";
const TIMEOUT: &str = "后端响应超时，请先核对历史记录。";
const INVALID: &str = "参数无效。";
const BUSY: &str = "后端忙，请稍后重试。";
const CANCELLED: &str = "任务已取消";

type Result<T> = std::result::Result<T, &'static str>;

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Header {
    version: u32,
    generation: String,
    request: u32,
    operation: String,
    kind: String,
    seq: u32,
    data: Value,
    size: u32,
}

impl Header {
    fn encode(&self, payload: &[u8]) -> Result<Vec<u8>> {
        let header = serde_json::to_vec(self).map_err(|_| INVALID)?;
        if header.len() > MAX_HEADER || payload.len() > MAX_BLOCK {
            return Err(INVALID);
        }
        let mut frame = Vec::with_capacity(4 + header.len() + payload.len());
        frame.extend((header.len() as u32).to_le_bytes());
        frame.extend(header);
        frame.extend(payload);
        Ok(frame)
    }

    fn read(input: &mut impl Read, generation: &str) -> Result<(Self, Vec<u8>)> {
        let mut prefix = [0; 4];
        input.read_exact(&mut prefix).map_err(|_| OFFLINE)?;
        let len = u32::from_le_bytes(prefix) as usize;
        if !(1..=MAX_HEADER).contains(&len) {
            return Err(OFFLINE);
        }
        let mut raw = vec![0; len];
        input.read_exact(&mut raw).map_err(|_| OFFLINE)?;
        let head: Self = serde_json::from_slice(&raw).map_err(|_| OFFLINE)?;
        if head.version != 1
            || head.generation != generation
            || head.size as usize > MAX_BLOCK
            || !head.data.is_object()
        {
            return Err(OFFLINE);
        }
        let mut payload = vec![0; head.size as usize];
        input.read_exact(&mut payload).map_err(|_| OFFLINE)?;
        Ok((head, payload))
    }
}

struct Pending {
    op: String,
    owner: Option<String>,
    seq: u32,
    cancelled: bool,
    events: Option<Channel<Value>>,
    bytes: Vec<u8>,
    done: oneshot::Sender<Result<Vec<u8>>>,
}

pub(super) enum Cancel<'a> {
    Clear,
    Message(&'a str),
    Preview(&'a str),
}

impl Cancel<'_> {
    fn matches(&self, pending: &Pending) -> bool {
        let preview = pending.op == "preview";
        let message = matches!(
            pending.op.as_str(),
            "process" | "stream_chat" | "sentence_audio" | "finish_audio" | "audio" | "example"
        );
        // 已开始的提交由 Python 串行处理，不能把结果未知的写入报告为已取消。
        match self {
            Self::Clear => preview || message,
            Self::Message(id) => message && pending.owner.as_deref() == Some(id),
            Self::Preview(id) => preview && pending.owner.as_deref() == Some(id),
        }
    }
}

fn is_wav(op: &str) -> bool {
    matches!(op, "audio" | "example" | "sentence_audio")
}

// 按错误码映射，绝不把进程返回的原始错误、内容或路径传给前端。
fn error(code: Option<&str>) -> &'static str {
    match code {
        Some("cancelled") => CANCELLED,
        Some("invalid") => INVALID,
        Some("settings") => "设置项无效。",
        Some("missing_deepseek") => "请先在设置中保存 DeepSeek 密钥。",
        Some("missing_soe") => "请先保存腾讯云凭据。",
        Some("verification") => "DeepSeek 密钥无效或无权访问，请在设置中更换。",
        Some("invalid_key") => "请输入有效的密钥，检查是否包含空格或换行。",
        Some("invalid_secret_id") => "请检查腾讯云 SecretId。",
        Some("speech") => "本地语音组件不可用，请重试。若仍失败，请重新安装完整应用。",
        Some("no_english") => "未识别到英语，请重试或靠近麦克风重新录音。",
        Some("silent") => "未检测到有效人声，请重新录制。",
        Some("vault") => "无法访问 Windows 凭据管理器，请检查系统凭据服务后重试。",
        Some("storage") => "无法读写本地记录，请检查磁盘空间和目录权限。",
        Some("incompatible") => "本地记录格式异常，已停止写入，请保留数据目录并检查。",
        Some("audio") => "本地音频无法读取，请检查应用数据目录。",
        Some("empty") => "请输入有效消息，长文本请分段发送。",
        Some("segments") => "分句合成未完成，请重试合成。",
        _ => {
            static MESSAGES: std::sync::OnceLock<Value> = std::sync::OnceLock::new();
            let messages = MESSAGES.get_or_init(|| {
                serde_json::from_str(include_str!(
                    "../../../backend/speaking_practice/cloud_errors.json"
                ))
                .expect("云端错误文案无效")
            });
            code.and_then(|key| messages.get(key))
                .and_then(Value::as_str)
                .unwrap_or("内部错误。")
        }
    }
}

#[derive(Default)]
struct Router {
    next: u32,
    last_vault: u32,
    closed: bool,
    waiting: HashMap<u32, Pending>,
    buffered: usize,
    control: VecDeque<(u32, Vec<u8>)>,
    chunks: VecDeque<(u32, Vec<u8>)>,
}

impl Router {
    fn push(&mut self, head: &Header) -> Result<()> {
        if self.control.len() >= 128 {
            return Err(BUSY);
        }
        self.control.push_back((head.request, head.encode(&[])?));
        Ok(())
    }

    fn start(
        &mut self,
        mut head: Header,
        wav: &[u8],
        events: Option<Channel<Value>>,
    ) -> Result<oneshot::Receiver<Result<Vec<u8>>>> {
        if self.closed || self.next == VAULT_START - 1 {
            return Err(OFFLINE);
        }
        if self.waiting.len() >= 32 || self.chunks.len() + wav.len().div_ceil(MAX_BLOCK) > 32 {
            return Err(BUSY);
        }
        let owner = head.data["args"]["id"].as_str().map(str::to_owned);
        self.next += 1;
        head.request = self.next;
        self.push(&head)?;
        head.kind = "chunk".into();
        head.data = json!({});
        for piece in wav.chunks(MAX_BLOCK) {
            head.seq += 1;
            head.size = piece.len() as u32;
            self.chunks.push_back((head.request, head.encode(piece)?));
        }
        let (done, answer) = oneshot::channel();
        self.waiting.insert(
            head.request,
            Pending {
                op: head.operation,
                owner,
                seq: 0,
                cancelled: false,
                events,
                bytes: vec![],
                done,
            },
        );
        Ok(answer)
    }

    fn cancel(&mut self, generation: &str, target: Cancel<'_>) -> Result<()> {
        let ids: Vec<_> = self
            .waiting
            .iter()
            .filter_map(|(&id, p)| (!p.cancelled && target.matches(p)).then_some(id))
            .collect();
        for request in ids {
            self.chunks.retain(|(id, _)| *id != request);
            // 同一写线程取走请求头后才能发送取消。未出队的请求直接撤掉。
            if let Some(pos) = self.control.iter().position(|(id, _)| *id == request) {
                self.control.remove(pos);
                let pending = self.waiting.remove(&request).ok_or(OFFLINE)?;
                let _ = pending.done.send(Err(CANCELLED));
                continue;
            }
            let pending = self.waiting.get_mut(&request).ok_or(OFFLINE)?;
            pending.cancelled = true;
            pending.events = None;
            let head = Header {
                version: 1,
                generation: generation.to_owned(),
                request,
                operation: pending.op.clone(),
                kind: "cancel".into(),
                seq: 0,
                data: json!({}),
                size: 0,
            };
            self.push(&head)?;
        }
        Ok(())
    }

    fn vault(&mut self, mut head: Header) -> Result<(Header, Request)> {
        if self.closed
            || head.request < VAULT_START
            || head.request <= self.last_vault
            || head.seq != 0
            || head.size != 0
            || head.kind != "vault"
        {
            return Err(OFFLINE);
        }
        let request = Request::parse(&head.operation, head.data.take()).ok_or(OFFLINE)?;
        self.last_vault = head.request;
        head.kind = "vault_result".into();
        Ok((head, request))
    }

    fn route(&mut self, head: Header, payload: Vec<u8>) -> Result<Option<(Channel<Value>, Value)>> {
        if self.closed {
            return Err(OFFLINE);
        }
        let pending = self.waiting.get_mut(&head.request).ok_or(OFFLINE)?;
        if pending.op != head.operation
            || pending.seq != head.seq
            || (head.kind != "chunk" && !payload.is_empty())
        {
            return Err(OFFLINE);
        }
        pending.seq = pending.seq.checked_add(1).ok_or(OFFLINE)?;
        let data = head.data;
        let result = match head.kind.as_str() {
            "progress" if pending.bytes.is_empty() => {
                if pending.cancelled {
                    return Ok(None);
                }
                let event = data.get("value").ok_or(OFFLINE)?;
                return Ok(pending
                    .events
                    .clone()
                    .map(|channel| (channel, event.clone())));
            }
            "chunk" if !payload.is_empty() && data == json!({}) => {
                self.buffered += payload.len();
                if self.buffered > MAX_RESULT {
                    return Err(OFFLINE);
                }
                pending.bytes.extend(payload);
                return Ok(None);
            }
            "success" if !pending.bytes.is_empty() => {
                let format = if is_wav(&pending.op) { "wav" } else { "json" };
                if data != json!({"bytes":pending.bytes.len(),"format":format}) {
                    return Err(OFFLINE);
                }
                Ok(())
            }
            "error" => Err(error(data["code"].as_str())),
            _ => return Err(OFFLINE),
        };
        let pending = self.waiting.remove(&head.request).ok_or(OFFLINE)?;
        self.buffered -= pending.bytes.len();
        let result = if pending.cancelled {
            Err(CANCELLED)
        } else {
            result.map(|_| pending.bytes)
        };
        let _ = pending.done.send(result);
        Ok(None)
    }
}

#[derive(Default)]
struct Pipes {
    router: Mutex<Router>,
    ready: Condvar,
}

impl Pipes {
    fn close(&self) {
        let mut router = self.router.lock().unwrap();
        router.closed = true;
        router.waiting.clear();
        router.control.clear();
        router.chunks.clear();
        self.ready.notify_one();
    }

    fn vault_worker(
        self: &Arc<Self>,
        entries: SandboxVault,
        execute: impl Fn(&Vault, Request) -> Value + Send + 'static,
    ) -> mpsc::SyncSender<(Header, Request)> {
        // 系统调用可能阻塞。一个有界队列串行执行，等待期间不持有管道路由锁。
        let (tx, rx) = mpsc::sync_channel::<(Header, Request)>(64);
        let pipes = self.clone();
        thread::spawn(move || {
            for (mut head, request) in rx {
                head.data = {
                    let vault = entries.0.lock().unwrap();
                    // 等待同一宿主的上一代凭据操作后，须复查本代连接仍有效。
                    if pipes.router.lock().unwrap().closed {
                        break;
                    }
                    execute(&vault, request)
                };
                let mut router = pipes.router.lock().unwrap();
                if router.closed {
                    break;
                }
                if router.push(&head).is_err() {
                    drop(router);
                    pipes.close();
                    break;
                }
                pipes.ready.notify_one();
            }
        });
        tx
    }

    fn read(
        self: &Arc<Self>,
        mut stdout: impl Read,
        generation: &str,
        entries: SandboxVault,
    ) -> Result<()> {
        let vault = self.vault_worker(entries, Vault::execute);
        loop {
            let (header, payload) = Header::read(&mut stdout, generation)?;
            if header.kind == "vault" {
                let job = self.router.lock().unwrap().vault(header)?;
                vault.try_send(job).map_err(|_| OFFLINE)?;
                continue;
            }
            let request = header.request;
            let event = self.router.lock().unwrap().route(header, payload)?;
            self.ready.notify_one();
            // Tauri 可在回调里触发新命令，发送时不能持有路由锁。
            if let Some((channel, value)) = event {
                // 失去一个进度订阅时仍可交付最终原文或句单，不中断其他请求。
                if channel.send(value).is_err() {
                    if let Some(pending) = self.router.lock().unwrap().waiting.get_mut(&request) {
                        pending.events = None;
                    }
                }
            }
        }
    }

    fn write(&self, mut stdin: impl Write) -> std::io::Result<()> {
        loop {
            let frame = {
                let mut router = self.router.lock().unwrap();
                loop {
                    if router.closed {
                        return Ok(());
                    }
                    if let Some((_, ctrl)) = router.control.pop_front() {
                        break ctrl;
                    }
                    if let Some((_, block)) = router.chunks.pop_front() {
                        break block;
                    }
                    router = self.ready.wait(router).unwrap();
                }
            };
            stdin.write_all(&frame)?;
        }
    }
}

pub struct Transport {
    generation: String,
    pipes: Arc<Pipes>,
}

impl Transport {
    pub fn new(
        stdin: ChildStdin,
        stdout: ChildStdout,
        generation: String,
        vault: SandboxVault,
    ) -> Self {
        let pipes = Arc::new(Pipes::default());
        let reader = pipes.clone();
        let expected = generation.clone();
        thread::spawn(move || {
            let _ = reader.read(stdout, &expected, vault);
            reader.close();
        });
        let writer = pipes.clone();
        thread::spawn(move || {
            let _ = writer.write(stdin);
            writer.close();
        });
        Self { generation, pipes }
    }

    pub async fn call(
        &self,
        op: &str,
        args: Value,
        wav: Vec<u8>,
        progress: Option<Channel<Value>>,
        timeout: Duration,
    ) -> Result<(Value, Vec<u8>)> {
        if wav.len() > 1_920_044 || (!wav.is_empty() && op != "preview") || !args.is_object() {
            return Err(INVALID);
        }
        let head = Header {
            version: 1,
            generation: self.generation.clone(),
            request: 0,
            operation: op.to_owned(),
            kind: "request".into(),
            seq: 0,
            data: json!({"args":args,"bytes":wav.len()}),
            size: 0,
        };
        let answer = self
            .pipes
            .router
            .lock()
            .unwrap()
            .start(head, &wav, progress)?;
        self.pipes.ready.notify_one();
        let bytes = match tokio::time::timeout(timeout, answer).await {
            Ok(answer) => answer.map_err(|_| OFFLINE)??,
            Err(_) => {
                self.close();
                return Err(TIMEOUT);
            }
        };
        if is_wav(op) {
            return Ok((Value::Null, bytes));
        }
        let value = serde_json::from_slice(&bytes).map_err(|_| {
            self.close();
            OFFLINE
        })?;
        Ok((value, vec![]))
    }

    pub fn closed(&self) -> bool {
        self.pipes.router.lock().unwrap().closed
    }
    pub fn close(&self) {
        self.pipes.close();
    }
    pub fn cancel(&self, target: Cancel<'_>) {
        let result = self
            .pipes
            .router
            .lock()
            .unwrap()
            .cancel(&self.generation, target);
        if result.is_err() {
            self.close();
        } else {
            self.pipes.ready.notify_one();
        }
    }
}

impl Drop for Transport {
    fn drop(&mut self) {
        self.close();
    }
}

#[cfg(test)]
mod tests;
