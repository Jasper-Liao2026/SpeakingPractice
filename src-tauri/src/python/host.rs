use super::{
    transport::{Cancel, Transport},
    vault::SharedVault,
    Result,
};
use serde_json::{json, Value};
use std::{
    ffi::OsString,
    io,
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

#[cfg(not(feature = "python-candidate"))]
const START: &str = "无法启动 Python 隔离后端，请检查开发环境后重试。";
#[cfg(feature = "python-candidate")]
const START: &str = "无法启动本地后端，请检查安装文件和应用数据目录。";
const HANDSHAKE: &str = "Python 后端握手失败，请检查版本和资源目录。";
const OFFLINE: &str = "后端连接中断，请先核对历史记录。未自动重发请求。";
const RESTART: &str = "后端恢复失败，请重启应用。";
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

#[derive(Clone)]
struct Launch {
    executable: PathBuf,
    args: Vec<OsString>,
    build: &'static str,
    models: PathBuf,
}

impl Launch {
    #[cfg(feature = "python-candidate")]
    fn packaged(resources: PathBuf, isolated: bool) -> Self {
        let backend = resources.join("backend");
        let (mode, build) = if isolated {
            ("--isolated-test", "candidate-test-1")
        } else {
            ("--serve", "candidate-1")
        };
        Self {
            executable: backend.join("sp-backend.exe"),
            args: vec![mode.into()],
            build,
            models: backend.join("speech"),
        }
    }

    #[cfg(any(test, not(feature = "python-candidate")))]
    fn development() -> Result<Self> {
        let project = Path::new(env!("CARGO_MANIFEST_DIR"));
        let backend = project.parent().ok_or(START)?.join("backend");
        // 直接启动基础解释器，避免 Windows venv 启动器再派生不受控进程。
        let cfg = std::fs::read_to_string(backend.join(".venv/pyvenv.cfg")).map_err(|_| START)?;
        let home = cfg
            .lines()
            .find_map(|s| s.strip_prefix("home = "))
            .ok_or(START)?;
        let executable = Path::new(home).join("python.exe");
        if !executable.is_absolute() {
            return Err(START);
        }
        let mut args = vec![
            "-I".into(),
            "-B".into(),
            "-S".into(),
            backend
                .join("speaking_practice/__main__.py")
                .into_os_string(),
        ];
        if cfg!(test) {
            args.push("--fixture-speech".into());
        }
        Ok(Self {
            executable,
            args,
            build: "sandbox-1",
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
    async fn start(launch: Launch, root: &Path, vault: SharedVault) -> Result<Self> {
        let mut cmd = Command::new(&launch.executable);
        cmd.args(&launch.args);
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
        let hello = json!({"build":launch.build,"capabilities":CAPABILITIES,"root":root,"models":launch.models});
        let (reply, bytes) = session
            .pipe
            .call("hello", hello, vec![], None, Duration::from_secs(5))
            .await
            .map_err(|_| HANDSHAKE)?;
        if reply != json!({"build":launch.build,"capabilities":CAPABILITIES}) || !bytes.is_empty() {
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

struct State {
    session: Option<Session>,
    temporary: Option<TempDir>,
    vault: SharedVault,
    attempts: u8,
    stopped: bool,
}

impl State {
    fn new(vault: SharedVault) -> Self {
        Self {
            session: None,
            temporary: None,
            vault,
            attempts: 0,
            stopped: false,
        }
    }
}

pub(super) struct Host {
    state: Mutex<State>,
    persistent: Option<PathBuf>,
    packaged: Option<Launch>,
}

#[cfg(any(test, not(feature = "python-candidate")))]
impl Default for Host {
    fn default() -> Self {
        Self {
            state: Mutex::new(State::new(SharedVault::default())),
            persistent: None,
            packaged: None,
        }
    }
}

impl Host {
    #[cfg(feature = "python-candidate")]
    pub(super) fn packaged(resources: PathBuf, data: Option<PathBuf>) -> keyring::Result<Self> {
        let launch = Launch::packaged(resources, data.is_none());
        let vault = if data.is_some() {
            let entries = super::vault::Vault::windows("SpeakingPractice")?;
            SharedVault(Arc::new(std::sync::Mutex::new(entries)))
        } else {
            SharedVault::default()
        };
        Ok(Self {
            state: Mutex::new(State::new(vault)),
            persistent: data,
            packaged: Some(launch),
        })
    }

    pub(super) fn isolated(&self) -> bool {
        self.persistent.is_none()
    }

    fn launch(&self) -> Result<Launch> {
        match &self.packaged {
            Some(launch) => Ok(launch.clone()),
            #[cfg(any(test, not(feature = "python-candidate")))]
            None => Launch::development(),
            #[cfg(all(feature = "python-candidate", not(test)))]
            None => Err(START),
        }
    }

    // 只有首次读取快照或断开后的下一次读取快照可以拉起进程。
    async fn connection(&self, op: &str) -> Result<Arc<Transport>> {
        let mut state = self.state.lock().await;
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
        let launch = self.launch()?;
        let root = if let Some(data) = &self.persistent {
            std::fs::create_dir_all(data).map_err(|_| START)?;
            data.as_path()
        } else {
            if state.temporary.is_none() {
                state.temporary = Some(
                    tempfile::Builder::new()
                        .prefix("SpeakingPractice-test-")
                        .tempdir()
                        .map_err(|_| START)?,
                );
            }
            state.temporary.as_ref().ok_or(START)?.path()
        };
        let session = Session::start(launch, root, state.vault.clone()).await?;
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
            let mut state = self.state.lock().await;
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
        let mut state = self.state.lock().await;
        state.stopped = true;
        state.session.take();
        state.temporary.take();
    }
}

#[cfg(test)]
mod tests;
