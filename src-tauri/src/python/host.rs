use super::{
    transport::{Cancel, Transport},
    vault::SandboxVault,
    Result,
};
use serde_json::{json, Value};
use std::{
    fs, io,
    os::windows::{
        io::{AsRawHandle, FromRawHandle, OwnedHandle},
        process::CommandExt,
    },
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::Arc,
    time::{Duration, Instant},
};
use tauri::ipc::{Channel, Response};
use tempfile::TempDir;
use tokio::sync::Mutex;
use uuid::Uuid;
use windows_sys::Win32::System::{
    JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
        SetInformationJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    },
    Threading::CREATE_NO_WINDOW,
};

const START: &str = "无法启动 Python 隔离后端，请检查开发环境后重试。";
const HANDSHAKE: &str = "Python 后端握手失败，请检查版本和资源目录。";
const OFFLINE: &str = "后端连接中断，请先核对历史记录。未自动重发请求。";
const RESTART: &str = "后端恢复失败，请重启应用。";
const BUILD: &str = "sandbox-1";
const CAPABILITIES: [&str; 4] = ["binary", "cancel", "progress", "vault"];

fn contain(child: &Child) -> io::Result<OwnedHandle> {
    // 未命名、不可继承的句柄由宿主独占。最后一个句柄关闭时 Windows 回收整个进程树。
    unsafe {
        let raw = CreateJobObjectW(std::ptr::null(), std::ptr::null());
        if raw.is_null() {
            return Err(io::Error::last_os_error());
        }
        let job = OwnedHandle::from_raw_handle(raw);
        let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        if SetInformationJobObject(
            raw,
            JobObjectExtendedLimitInformation,
            std::ptr::from_ref(&limits).cast(),
            std::mem::size_of_val(&limits) as u32,
        ) == 0
            || AssignProcessToJobObject(raw, child.as_raw_handle()) == 0
        {
            return Err(io::Error::last_os_error());
        }
        Ok(job)
    }
}

struct Launch {
    executable: PathBuf,
    entry: PathBuf,
    models: PathBuf,
}

impl Launch {
    fn development() -> Result<Self> {
        let project = Path::new(env!("CARGO_MANIFEST_DIR"));
        let backend = project.parent().ok_or(START)?.join("backend");
        // 直接启动基础解释器，避免 Windows venv 启动器再派生不受控进程。
        let cfg = fs::read_to_string(backend.join(".venv/pyvenv.cfg")).map_err(|_| START)?;
        let home = cfg
            .lines()
            .find_map(|s| s.strip_prefix("home = "))
            .ok_or(START)?;
        let executable = Path::new(home).join("python.exe");
        if !executable.is_absolute() {
            return Err(START);
        }
        Ok(Self {
            executable,
            entry: backend.join("speaking_practice/__main__.py"),
            models: project.join("speech"),
        })
    }
}

struct Session {
    pipe: Arc<Transport>,
    child: Child,
    _job: OwnedHandle,
}

impl Session {
    async fn start(launch: Launch, root: &Path, vault: SandboxVault) -> Result<Self> {
        let mut cmd = Command::new(&launch.executable);
        cmd.args(["-I", "-B", "-S"]).arg(&launch.entry);
        // 旧版契约使用固定的 WAV 和转写，隔离窗口仍加载本机识别模型。
        #[cfg(test)]
        cmd.arg("--fixture-speech");
        cmd.current_dir(root)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .creation_flags(CREATE_NO_WINDOW)
            .env_clear();
        for key in ["SystemRoot", "TEMP", "TMP"] {
            if let Some(value) = std::env::var_os(key) {
                cmd.env(key, value);
            }
        }
        let mut child = cmd.spawn().map_err(|_| START)?;
        // 子进程先等待 hello。挂入 Job 失败时不发送任何请求。
        let job = contain(&child).map_err(|_| {
            let _ = child.kill();
            let _ = child.wait();
            START
        })?;
        let pipe = Transport::new(
            child.stdin.take().unwrap(),
            child.stdout.take().unwrap(),
            Uuid::new_v4().to_string(),
            vault,
        );
        let session = Self {
            pipe: Arc::new(pipe),
            child,
            _job: job,
        };
        let hello =
            json!({"build":BUILD,"capabilities":CAPABILITIES,"root":root,"models":launch.models});
        let (reply, bytes) = session
            .pipe
            .call("hello", hello, vec![], None, Duration::from_secs(5))
            .await
            .map_err(|_| HANDSHAKE)?;
        if reply != json!({"build":BUILD,"capabilities":CAPABILITIES}) || !bytes.is_empty() {
            return Err(HANDSHAKE);
        }
        Ok(session)
    }
}

impl Drop for Session {
    fn drop(&mut self) {
        self.pipe.close();
        let deadline = Instant::now() + Duration::from_millis(400);
        while Instant::now() < deadline {
            if matches!(self.child.try_wait(), Ok(Some(_))) {
                return;
            }
            std::thread::sleep(Duration::from_millis(10));
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

#[derive(Default)]
struct State {
    session: Option<Session>,
    root: Option<TempDir>,
    vault: SandboxVault,
    attempts: u8,
    stopped: bool,
}

#[derive(Default)]
pub(super) struct Host(Mutex<State>);

impl Host {
    // 只有首次读取快照或断开后的下一次读取快照可以拉起进程。
    async fn connection(&self, op: &str) -> Result<Arc<Transport>> {
        let mut state = self.0.lock().await;
        if state.stopped {
            return Err(OFFLINE);
        }
        if let Some(active) = &state.session {
            if !active.pipe.closed() {
                return Ok(active.pipe.clone());
            }
        }
        state.session.take();
        if op != "snapshot" {
            return Err(OFFLINE);
        }
        if state.attempts >= 2 {
            return Err(RESTART);
        }
        state.attempts += 1;
        if state.root.is_none() {
            state.root = Some(
                tempfile::Builder::new()
                    .prefix("SpeakingPractice-test-")
                    .tempdir()
                    .map_err(|_| START)?,
            );
        }
        let root = state.root.as_ref().ok_or(START)?;
        let session =
            Session::start(Launch::development()?, root.path(), state.vault.clone()).await?;
        let pipe = session.pipe.clone();
        state.session = Some(session);
        Ok(pipe)
    }

    pub(super) async fn call(
        &self,
        op: &str,
        args: Value,
        wav: Vec<u8>,
        events: Option<Channel<Value>>,
    ) -> Result<(Value, Vec<u8>)> {
        let pipe = self.connection(op).await?;
        match (op, args.get("id")) {
            ("remove", Some(Value::Null)) => pipe.cancel(Cancel::Clear),
            ("remove", Some(Value::String(id))) => pipe.cancel(Cancel::Message(id)),
            ("discard_preview", Some(Value::String(id))) => pipe.cancel(Cancel::Preview(id)),
            _ => {}
        }
        // 预览顺序执行两次 90 秒推理。满一分钟的 SOE 最多四片，每片 40 秒。
        let timeout = match op {
            "preview" => 190,
            "process" if args["stage"] == "soe" => 170,
            _ => 100,
        };
        let result = pipe
            .call(op, args, wav, events, Duration::from_secs(timeout))
            .await;
        if pipe.closed() {
            let mut state = self.0.lock().await;
            if state
                .session
                .as_ref()
                .is_some_and(|s| Arc::ptr_eq(&pipe, &s.pipe))
            {
                state.session.take();
            }
            // 传输失败后统一通知前端只读对账。已收到的完整终态仍然有效。
            return result.map_err(|_| OFFLINE);
        }
        result
    }

    pub(super) async fn json(&self, op: &str, args: Value) -> Result<Value> {
        self.call(op, args, vec![], None).await.map(|r| r.0)
    }

    pub(super) async fn audio(&self, op: &str, args: Value) -> Result<Response> {
        self.call(op, args, vec![], None)
            .await
            .map(|r| Response::new(r.1))
    }

    pub(super) async fn shutdown(&self) {
        let mut state = self.0.lock().await;
        state.stopped = true;
        state.session.take();
        state.root.take();
    }
}

#[cfg(test)]
mod tests;
