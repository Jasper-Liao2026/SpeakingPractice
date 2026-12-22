//! T003 的有界小帧试验，仅供集成测试使用。独立读写线程，管道写满不阻塞超时。
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    io::{self, Read, Write},
    path::Path,
    process::{Child, Command, Stdio},
    sync::{mpsc, Arc, Mutex},
    thread,
    time::Duration,
};
use tauri::ipc::Channel;
use tokio::sync::oneshot;

const OFFLINE: &str = "后端连接已断开";
const TIMEOUT: &str = "请求超时";
pub const CANCELLED: &str = "任务已取消";
type Answer = Result<(Value, Vec<u8>), &'static str>;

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

struct Pending {
    operation: String,
    seq: u32,
    events: Option<Channel<Value>>,
    done: oneshot::Sender<Answer>,
}

#[derive(Default)]
struct Router {
    next: u32,
    closed: bool,
    waiting: HashMap<u32, Pending>,
}

impl Router {
    fn close(&mut self) {
        self.closed = true;
        self.waiting.clear(); // 释放所有应答发送端，逐个唤醒等待者。
    }

    fn route(&mut self, header: Header, payload: Vec<u8>) -> io::Result<()> {
        let invalid = io::ErrorKind::InvalidData;
        let pending = self.waiting.get_mut(&header.request).ok_or(invalid)?;
        if pending.seq != header.seq
            || pending.operation != header.operation
            || !header.data.is_object()
        {
            return Err(invalid.into());
        }
        let result = match header.kind.as_str() {
            "progress" if payload.is_empty() => {
                pending.seq += 1;
                pending
                    .events
                    .as_ref()
                    .ok_or(invalid)?
                    .send(header.data)
                    .map_err(|_| invalid)?;
                return Ok(());
            }
            "success" => Ok((header.data, payload)),
            "error" if payload.is_empty() => Err(CANCELLED),
            _ => return Err(invalid.into()),
        };
        let _ = self
            .waiting
            .remove(&header.request)
            .unwrap()
            .done
            .send(result);
        Ok(())
    }
}

fn receive(mut input: impl Read, generation: &str, router: &Mutex<Router>) -> io::Result<()> {
    loop {
        let mut prefix = [0; 4];
        input.read_exact(&mut prefix)?;
        let size = u32::from_le_bytes(prefix);
        if !(1..=65536).contains(&size) {
            return Err(io::ErrorKind::InvalidData.into());
        }
        let mut bytes = vec![0; size as usize];
        input.read_exact(&mut bytes)?;
        let head: Header = serde_json::from_slice(&bytes)?;
        if head.version != 1 || head.generation != generation || head.size > 262144 {
            return Err(io::ErrorKind::InvalidData.into());
        }
        let mut data = vec![0; head.size as usize];
        input.read_exact(&mut data)?;
        router.lock().unwrap().route(head, data)?;
    }
}

pub struct Bridge {
    child: Mutex<Child>,
    input: Option<mpsc::SyncSender<Vec<u8>>>,
    writer: Option<thread::JoinHandle<()>>,
    reader: Option<thread::JoinHandle<()>>,
    router: Arc<Mutex<Router>>,
    generation: String,
    version: u32,
}

impl Bridge {
    pub fn start(dir: &Path, version: u32) -> Self {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../backend");
        // Windows 的 venv 启动器可能再派生解释器，直接启动同一环境的基础解释器。
        let cfg = std::fs::read_to_string(root.join(".venv/pyvenv.cfg")).unwrap();
        let home = cfg
            .lines()
            .find_map(|line| line.strip_prefix("home = "))
            .unwrap();
        let mut child = Command::new(Path::new(home).join("python.exe"))
            .args(["-I", "-B", "-S"])
            .arg(root.join("tests/fake_backend.py"))
            .current_dir(dir)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .expect("请先在 backend/.venv 准备 Python 环境");
        let mut input = child.stdin.take().unwrap();
        let output = child.stdout.take().unwrap();
        let router = Arc::new(Mutex::new(Router::default()));
        let generation = uuid::Uuid::new_v4().to_string();
        let receiver = router.clone();
        let expected = generation.clone();
        let reader = thread::spawn(move || {
            let _ = receive(output, &expected, &receiver);
            receiver.lock().unwrap().close();
        });
        let (tx, rx) = mpsc::sync_channel::<Vec<u8>>(8);
        let sender = router.clone();
        let writer = thread::spawn(move || {
            for header in rx {
                let length = (header.len() as u32).to_le_bytes();
                if input
                    .write_all(&length)
                    .and_then(|_| input.write_all(&header))
                    .is_err()
                {
                    sender.lock().unwrap().close();
                    break;
                }
            }
        });
        Self {
            child: child.into(),
            input: Some(tx),
            writer: Some(writer),
            reader: Some(reader),
            router,
            generation,
            version,
        }
    }

    fn send(&self, request: u32, operation: &str, kind: &str, data: Value) -> io::Result<()> {
        let header = serde_json::to_vec(&Header {
            version: self.version,
            generation: self.generation.clone(),
            request,
            operation: operation.to_owned(),
            kind: kind.to_owned(),
            seq: 0,
            data,
            size: 0,
        })?;
        if header.len() > 65536 {
            return Err(io::ErrorKind::InvalidInput.into());
        }
        self.input
            .as_ref()
            .unwrap()
            .try_send(header)
            .map_err(|_| io::ErrorKind::WouldBlock.into())
    }

    pub async fn call(
        &self,
        operation: &str,
        data: Value,
        events: Option<Channel<Value>>,
    ) -> Answer {
        let (done, wait) = oneshot::channel();
        let request = {
            let mut router = self.router.lock().unwrap();
            if router.closed {
                return Err(OFFLINE);
            }
            router.next += 1;
            let id = router.next;
            router.waiting.insert(
                id,
                Pending {
                    operation: operation.to_owned(),
                    seq: 0,
                    events,
                    done,
                },
            );
            id
        };
        if self.send(request, operation, "request", data).is_err() {
            self.stop();
            return Err(OFFLINE);
        }
        let limit = if operation == "stall" {
            Duration::from_millis(200)
        } else {
            Duration::from_secs(8)
        };
        match tokio::time::timeout(limit, wait).await {
            Ok(answer) => answer.unwrap_or(Err(OFFLINE)),
            Err(_) => {
                self.stop();
                Err(TIMEOUT)
            }
        }
    }

    pub fn cancel(&self, channel: u32) {
        let id = self
            .router
            .lock()
            .unwrap()
            .waiting
            .iter()
            .find(|(_, p)| p.events.as_ref().is_some_and(|e| e.id() == channel))
            .map(|(id, _)| *id)
            .unwrap();
        if self.send(id, "stream_chat", "cancel", json!({})).is_err() {
            self.stop();
        }
    }

    fn stop(&self) {
        self.router.lock().unwrap().close();
        let mut child = self.child.lock().unwrap();
        let _ = child.kill();
        let _ = child.wait();
    }
}

impl Drop for Bridge {
    fn drop(&mut self) {
        self.stop();
        self.input.take();
        self.writer.take().unwrap().join().unwrap();
        self.reader.take().unwrap().join().unwrap();
    }
}
