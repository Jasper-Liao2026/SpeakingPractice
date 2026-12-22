//! cargo test --locked --test duplex -- --ignored
//! Tauri 用测试运行时替代窗口，命令反序列化、Channel 和二进制 Response 走真实 IPC 处理器。
#[path = "duplex/bridge.rs"]
mod bridge;

use bridge::{Bridge, CANCELLED};
use serde_json::{json, Value};
use std::{sync::mpsc, thread, time::Duration};
use tauri::{
    ipc::{CallbackFn, Channel, InvokeResponseBody, Response},
    test::{get_ipc_response, mock_builder, mock_context, noop_assets, MockRuntime, INVOKE_KEY},
    webview::InvokeRequest,
    Manager, State, WebviewWindow, WebviewWindowBuilder,
};

#[tauri::command]
async fn stream_chat(
    state: State<'_, Bridge>,
    id: String,
    progress: Channel<Value>,
) -> Result<Value, &'static str> {
    state
        .call("stream_chat", json!({"id": id}), Some(progress))
        .await
        .map(|r| r.0)
}

#[tauri::command]
async fn snapshot(state: State<'_, Bridge>) -> Result<Value, &'static str> {
    state.call("snapshot", json!({}), None).await.map(|r| r.0)
}

#[tauri::command]
async fn sentence_audio(
    state: State<'_, Bridge>,
    id: String,
    index: usize,
) -> Result<Response, &'static str> {
    state
        .call("sentence_audio", json!({"id": id,"index": index}), None)
        .await
        .map(|r| Response::new(r.1))
}

fn invoke(
    view: &WebviewWindow<MockRuntime>,
    cmd: &str,
    body: Value,
) -> Result<InvokeResponseBody, Value> {
    get_ipc_response(
        view,
        InvokeRequest {
            cmd: cmd.into(),
            callback: CallbackFn(0),
            error: CallbackFn(1),
            url: "http://tauri.localhost".parse().unwrap(),
            body: body.into(),
            headers: Default::default(),
            invoke_key: INVOKE_KEY.to_string(),
        },
    )
}

fn request(bridge: &Bridge, operation: &str) -> Result<Value, &'static str> {
    tauri::async_runtime::block_on(bridge.call(operation, json!({}), None)).map(|r| r.0)
}

#[test]
#[ignore = "需要 backend/.venv 下的 Windows Python 3.12"]
fn audio_and_cancellation_before_stream_completion() {
    let dir = tempfile::tempdir().unwrap();
    let bridge = Bridge::start(dir.path(), 1);
    assert_eq!(request(&bridge, "hello").unwrap()["build"], "duplex-test");
    let (tx, rx) = mpsc::channel();
    let app = mock_builder()
        .manage(bridge)
        .invoke_handler(tauri::generate_handler![
            stream_chat,
            sentence_audio,
            snapshot
        ])
        .channel_interceptor(move |_, channel, seq, body| {
            if let InvokeResponseBody::Json(s) = body {
                let value: Value = serde_json::from_str(s).unwrap();
                let _ = tx.send((channel.0, seq, value));
            }
            true
        })
        .build(mock_context(noop_assets()))
        .unwrap();
    let view = WebviewWindowBuilder::new(&app, "main", Default::default())
        .build()
        .unwrap();
    let start = |id: &'static str, channel: u32| {
        let window = view.clone();
        thread::spawn(move || {
            invoke(
                &window,
                "stream_chat",
                json!({"id":id,"progress":format!("__CHANNEL__:{channel}")}),
            )
        })
    };
    let event = || rx.recv_timeout(Duration::from_secs(5)).unwrap();
    let chat = start("a", 11);
    assert_eq!(event(), (11, 0, json!({"id":"reply-a","delta":"Hello!"})));
    assert_eq!(event(), (11, 1, json!({"id":"reply-a","index":0})));
    let other = start("b", 12);
    assert_eq!(event(), (12, 0, json!({"id":"reply-b","delta":"Hello!"})));
    assert_eq!(event(), (12, 1, json!({"id":"reply-b","index":0})));
    let pending = || {
        invoke(&view, "snapshot", json!({}))
            .unwrap()
            .deserialize::<Value>()
            .unwrap()["pending"]
            .clone()
    };
    assert_eq!(pending(), 2);
    app.state::<Bridge>().cancel(12);
    assert!(matches!(other.join().unwrap(), Err(msg) if msg == CANCELLED));
    assert_eq!(pending(), 1);
    let InvokeResponseBody::Raw(wav) =
        invoke(&view, "sentence_audio", json!({"id":"reply-a","index":0})).unwrap()
    else {
        panic!("音频应通过二进制应答返回")
    };
    assert_eq!(wav.len(), 4844);
    assert_eq!(&wav[..4], b"RIFF");
    assert_eq!(&wav[8..12], b"WAVE");
    assert!(!chat.is_finished());
    assert!(rx.try_recv().is_err());
    request(&app.state::<Bridge>(), "release").unwrap();
    assert_eq!(event(), (11, 2, json!({"id":"reply-a","delta":" Bye!"})));
    assert_eq!(event(), (11, 3, json!({"id":"reply-a","index":1})));
    let final_reply = chat
        .join()
        .unwrap()
        .unwrap()
        .deserialize::<Value>()
        .unwrap();
    assert_eq!(
        final_reply,
        json!({"id":"reply-a","sentences":["Hello!","Bye!"]})
    );
    assert_eq!(pending(), 0);
    drop(view);
    drop(app);
    assert_eq!(dir.path().read_dir().unwrap().count(), 0);
}

#[test]
#[ignore = "需要 backend/.venv 下的 Windows Python 3.12"]
fn blocked_writer_does_not_block_deadlines_or_shutdown() {
    let dir = tempfile::tempdir().unwrap();
    let bridge = Bridge::start(dir.path(), 1);
    request(&bridge, "hello").unwrap();
    request(&bridge, "stop_reading").unwrap();
    let started = std::time::Instant::now();
    let large = || json!({"padding":"x".repeat(64000)});
    let (deadline, first, second, third) = tauri::async_runtime::block_on(async {
        tokio::join!(
            bridge.call("stall", large(), None),
            bridge.call("snapshot", large(), None),
            bridge.call("snapshot", large(), None),
            bridge.call("snapshot", large(), None),
        )
    });
    assert_eq!(deadline.unwrap_err(), "请求超时");
    for pending in [first, second, third] {
        assert_eq!(pending.unwrap_err(), "后端连接已断开");
    }
    drop(bridge);
    assert!(started.elapsed() < Duration::from_secs(3));
}

#[test]
#[ignore = "需要 backend/.venv 下的 Windows Python 3.12"]
fn malformed_or_stalled_connections_are_retired() {
    let dir = tempfile::tempdir().unwrap();
    for (version, operation) in [
        (2, "hello"),
        (1, "short"),
        (1, "oversize"),
        (1, "exit"),
        (1, "stall"),
    ] {
        let bridge = Bridge::start(dir.path(), version);
        if version == 1 {
            request(&bridge, "hello").unwrap();
        }
        let error = request(&bridge, operation).unwrap_err();
        assert_eq!(
            error,
            if operation == "stall" {
                "请求超时"
            } else {
                "后端连接已断开"
            }
        );
        assert!(request(&bridge, "snapshot").is_err());
    }
    let fresh = Bridge::start(dir.path(), 1);
    request(&fresh, "hello").unwrap();
    assert_eq!(request(&fresh, "snapshot").unwrap()["pending"], 0);
    drop(fresh);
    assert_eq!(dir.path().read_dir().unwrap().count(), 0);
}
