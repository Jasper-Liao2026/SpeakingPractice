use super::*;
use std::thread;
use tauri::async_runtime::block_on;
use windows_sys::Win32::{
    Foundation::WAIT_OBJECT_0,
    System::Threading::{OpenProcess, WaitForSingleObject, PROCESS_SYNCHRONIZE},
};

#[cfg(feature = "python-candidate")]
#[test]
fn packaged_startup_binds_mode_to_build_and_resource_paths() {
    use super::super::isolated_mode;
    assert_eq!(isolated_mode(&[]), Some(false));
    assert_eq!(isolated_mode(&["--isolated-test".into()]), Some(true));
    for invalid in [
        vec!["--isolated".into()],
        vec!["--serve".into()],
        vec!["--isolated-test".into(), "--serve".into()],
    ] {
        assert_eq!(isolated_mode(&invalid), None);
    }
    let dir = tempfile::tempdir().unwrap();
    let resources = dir.path().join("中文 资源");
    for (isolated, argument, build) in [
        (false, "--serve", "candidate-1"),
        (true, "--isolated-test", "candidate-test-1"),
    ] {
        let launch = Launch::packaged(resources.clone(), isolated);
        assert_eq!(launch.args, [argument]);
        assert_eq!(launch.build, build);
        assert_eq!(launch.executable, resources.join("backend/sp-backend.exe"));
        assert_eq!(launch.models, resources.join("backend/speech"));
    }
    // 不接触正式凭据和用户数据，缺失随包程序时也不能回退到开发解释器。
    block_on(async {
        let host = Host::packaged(resources, None).unwrap();
        assert!(host.isolated());
        assert_eq!(host.json("snapshot", json!({})).await, Err(START));
        let tmp = host
            .state
            .lock()
            .await
            .temporary
            .as_ref()
            .unwrap()
            .path()
            .to_owned();
        assert_eq!(tmp.read_dir().unwrap().count(), 0);
        host.shutdown().await;
        assert!(!tmp.exists());
    });
}

#[test]
fn missing_runtime_and_failed_handshake_never_open_storage() {
    block_on(async {
        let dir = tempfile::tempdir().unwrap();
        let mut missing = Launch::development().unwrap();
        missing.executable = dir.path().join("missing.exe");
        assert!(matches!(
            Session::start(missing, dir.path(), SharedVault::default()).await,
            Err(START)
        ));
        let mut wrong = Launch::development().unwrap();
        wrong.models = dir.path().join("missing-speech");
        assert!(matches!(
            Session::start(wrong, dir.path(), SharedVault::default()).await,
            Err(HANDSHAKE)
        ));
        assert_eq!(dir.path().read_dir().unwrap().count(), 0);
    });
}

#[test]
fn restart_only_on_snapshot_and_never_replay_writes() {
    block_on(async {
        let host = Host::default();
        let mut saved = Vec::new();
        for attempt in 1..=2 {
            let snapshot = host.json("snapshot", json!({})).await.unwrap();
            assert_eq!(snapshot["messages"], json!(saved));
            saved.push(host.json("add", json!({"text":"temporary"})).await.unwrap());
            {
                let mut state = host.state.lock().await;
                assert_eq!(state.attempts, attempt);
                let session = state.session.as_mut().unwrap();
                session.child.kill().unwrap();
                session.child.wait().unwrap();
                tokio::time::timeout(Duration::from_secs(3), async {
                    while !session.pipe.closed() {
                        tokio::time::sleep(Duration::from_millis(5)).await;
                    }
                })
                .await
                .unwrap();
            }
            assert_eq!(
                host.json("add", json!({"text":"no replay"})).await,
                Err(OFFLINE)
            );
        }
        assert_eq!(host.json("snapshot", json!({})).await, Err(RESTART));
        host.shutdown().await;
        assert_eq!(host.json("snapshot", json!({})).await, Err(OFFLINE));
    });
}

#[test]
fn vault_lives_across_backend_restart_but_not_across_hosts() {
    block_on(async {
        let host = Host::default();
        let initial = host.json("snapshot", json!({})).await.unwrap();
        assert_eq!(initial["deepseek"], true);
        assert_eq!(initial["soe"], true);
        for (action, value, id) in [
            ("deepseek", "mock-new", ""),
            ("enable", "", ""),
            ("clearSoe", "", ""),
        ] {
            host.json(
                "configure",
                json!({"action":action,"value":value,"secretId":id}),
            )
            .await
            .unwrap();
        }
        let saved = host.json("snapshot", json!({})).await.unwrap();
        assert_eq!(saved["soe"], false);
        assert_eq!(saved["settings"]["consent"], Value::Null);
        assert_eq!(saved["messages"].as_array().unwrap().len(), 1);
        // 关闭第一代连接，下一次快照使用新的 Python 进程。
        host.state.lock().await.session.take();
        assert_eq!(host.json("snapshot", json!({})).await.unwrap(), saved);
        let entries = host.state.lock().await.vault.clone();
        let read = super::super::vault::Request::parse("read", json!({"slot":"deepseek"})).unwrap();
        assert_eq!(
            entries.0.lock().unwrap().execute(read),
            json!({"value":"mock-new"})
        );
        assert_eq!(
            host.json(
                "configure",
                json!({"action":"test","value":"","secretId":""})
            )
            .await
            .unwrap(),
            Value::Null
        );
        host.shutdown().await;

        let other = Host::default();
        assert_eq!(other.json("snapshot", json!({})).await.unwrap(), initial);
        other.shutdown().await;
    });
}

#[test]
fn closing_job_reaps_both_generations_of_children() {
    let launch = Launch::development().unwrap();
    let mut parent = Command::new(launch.executable)
        .args([
            "-I",
            "-B",
            "-S",
            "-c",
            r#"
import sys, subprocess, time
sys.stdin.buffer.read(1)
with subprocess.Popen([sys.executable, '-I', '-S', '-c', 'import time; time.sleep(12)'],
    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as worker:
    print(worker.pid,flush=True)
    time.sleep(12)
"#,
        ])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .creation_flags(CREATE_NO_WINDOW)
        .spawn()
        .unwrap();
    let job = contain(&parent).unwrap();
    use std::io::{BufRead, BufReader, Write};
    parent.stdin.take().unwrap().write_all(b"x").unwrap();
    let mut stdout = BufReader::new(parent.stdout.take().unwrap());
    let (tx, rx) = std::sync::mpsc::channel();
    let reader = thread::spawn(move || {
        let mut line = String::new();
        stdout.read_line(&mut line).unwrap();
        tx.send(line).unwrap();
    });
    let pid = rx
        .recv_timeout(Duration::from_secs(4))
        .unwrap()
        .trim()
        .parse()
        .unwrap();
    reader.join().unwrap();
    // 保留内核句柄，避免 PID 回收后误判。
    let worker = unsafe {
        let handle = OpenProcess(PROCESS_SYNCHRONIZE, 0, pid);
        assert!(!handle.is_null());
        OwnedHandle::from_raw_handle(handle)
    };
    drop(job);
    for handle in [parent.as_raw_handle(), worker.as_raw_handle()] {
        assert_eq!(unsafe { WaitForSingleObject(handle, 3000) }, WAIT_OBJECT_0);
    }
    parent.wait().unwrap();
}
