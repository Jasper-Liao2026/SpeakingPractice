use super::*;
use serde_json::Value;
use std::{collections::HashMap, sync::mpsc, thread, time::Duration};
use tauri::{
    ipc::{CallbackFn, InvokeResponseBody},
    test::{get_ipc_response, mock_builder, mock_context, noop_assets, MockRuntime, INVOKE_KEY},
    webview::InvokeRequest,
    WebviewWindow, WebviewWindowBuilder,
};
use uuid::Uuid;

type View = WebviewWindow<MockRuntime>;
fn invoke(view: &View, cmd: &str, args: Value) -> std::result::Result<Value, Value> {
    let body = get_ipc_response(
        view,
        InvokeRequest {
            cmd: cmd.into(),
            callback: CallbackFn(0),
            error: CallbackFn(1),
            url: "http://tauri.localhost".parse().unwrap(),
            body: args.into(),
            headers: Default::default(),
            invoke_key: INVOKE_KEY.to_owned(),
        },
    )?;
    match body {
        InvokeResponseBody::Json(s) => Ok(serde_json::from_str(&s).unwrap()),
        InvokeResponseBody::Raw(bytes) => Ok(json!(bytes)),
    }
}

fn window() -> (tauri::App<MockRuntime>, View, mpsc::Receiver<Value>) {
    let (tx, rx) = mpsc::channel();
    let app = register(mock_builder().manage(Host::default()))
        .channel_interceptor(move |_, _, _, body| {
            if let InvokeResponseBody::Json(data) = body {
                tx.send(serde_json::from_str(data).unwrap()).unwrap();
            }
            true
        })
        .build(mock_context(noop_assets()))
        .unwrap();
    let view = WebviewWindowBuilder::new(&app, "main", Default::default())
        .build()
        .unwrap();
    (app, view, rx)
}

fn normalize(value: &mut Value, ids: &mut HashMap<String, String>) {
    match value {
        Value::String(s) if Uuid::parse_str(s).is_ok() => {
            let next = ids.len() + 1;
            *s = ids
                .entry(s.clone())
                .or_insert_with(|| format!("uuid-{next}"))
                .clone();
        }
        Value::Object(obj) => obj.values_mut().for_each(|v| normalize(v, ids)),
        Value::Array(items) => items.iter_mut().for_each(|v| normalize(v, ids)),
        _ => {}
    }
}

const VOICE: &[u8] = include_bytes!("../../../specs/002-python-backend/baseline/16000.wav");
const TONE: &[u8] = include_bytes!("../../../specs/002-python-backend/baseline/24000.wav");

#[test]
fn replay_legacy_commands() {
    let (_app, view, rx) = window();
    let mut ids = HashMap::<String, String>::new();
    let cases: Vec<Value> = serde_json::from_str(include_str!(
        "../../../specs/002-python-backend/baseline/commands.json"
    ))
    .unwrap();
    assert_eq!(cases.len(), 27);
    for case in cases {
        let op = case["command"].as_str().unwrap();
        let mut args = case["args"].clone();
        for field in args.as_object_mut().unwrap().values_mut() {
            if let Some(alias) = field.as_str().filter(|s| s.starts_with("uuid-")) {
                *field = json!(ids.iter().find(|(_, v)| v.as_str() == alias).unwrap().0);
            }
        }
        if args["progress"] == "Channel" {
            args["progress"] = json!("__CHANNEL__:1");
        }
        if args["wav"] == "16000.wav" {
            args["wav"] = json!(VOICE);
        }
        let result = invoke(&view, op, args);
        let mut events: Vec<_> = rx.try_iter().collect();
        for event in &mut events {
            normalize(event, &mut ids);
        }
        assert_eq!(
            json!(events),
            case.get("events").cloned().unwrap_or(json!([])),
            "{op}"
        );
        if let Some(error) = case.get("error") {
            assert_eq!(result.unwrap_err(), *error, "{op}");
            continue;
        }
        let mut actual = result.unwrap_or_else(|e| panic!("{op}: {e}"));
        let expected = &case["result"];
        if let Some(name) = expected["wav"].as_str() {
            let bytes = if name == "16000.wav" { VOICE } else { TONE };
            assert_eq!(actual, json!(bytes));
            assert_eq!(expected["bytes"], bytes.len());
        } else {
            normalize(&mut actual, &mut ids);
            assert_eq!(actual, *expected, "{op}");
        }
    }
}

#[test]
fn sandbox_accepts_only_virtual_credentials_and_rechecks_consent() {
    let (_app, view, _rx) = window();
    let snapshot = || invoke(&view, "snapshot", json!({})).unwrap();
    let configure = |action: &str, value: &str, secret_id: &str| {
        invoke(
            &view,
            "configure",
            json!({"action":action,"value":value,"secretId":secret_id}),
        )
    };
    assert_eq!(snapshot()["messages"], json!([]));
    for (action, value, id) in [
        ("deepseek", "other", ""),
        ("deepseek", "mock-key", "mockId"),
        ("soe", "mock-key", "other"),
        ("soe", "other", "mockId"),
        ("soe", "mock-invalid", "mockId"),
    ] {
        assert_eq!(
            configure(action, value, id).unwrap_err(),
            "隔离测试仅接受指定的虚拟凭据。"
        );
    }
    configure("clearKey", "", "").unwrap();
    assert_eq!(
        configure("test", "", "").unwrap_err(),
        "请先在设置中保存 DeepSeek 密钥。"
    );
    assert_eq!(
        configure("deepseek", "mock-invalid", "").unwrap_err(),
        "DeepSeek 密钥无效或无权访问，请在设置中更换。"
    );
    assert_eq!(snapshot()["deepseek"], false);
    let greeting = configure("deepseek", "mock-new", "").unwrap();
    assert_eq!(greeting["role"], "assistant");
    assert!(configure("deepseek", "mock-invalid", "").is_err());
    assert_eq!(configure("test", "", "").unwrap(), Value::Null);
    configure("enable", "", "").unwrap();
    let previous = snapshot()["settings"]["consent"].clone();
    assert!(previous.is_string());
    configure("soe", "mock-new", "mockId").unwrap();
    assert_eq!(snapshot()["settings"]["consent"], Value::Null);
    configure("enable", "", "").unwrap();
    let fresh = snapshot()["settings"]["consent"].clone();
    assert!(fresh.is_string() && fresh != previous);
    configure("clearSoe", "", "").unwrap();
    assert_eq!(
        configure("enable", "", "").unwrap_err(),
        "请先保存腾讯云凭据。"
    );
    let state = snapshot();
    assert_eq!(state["messages"], json!([greeting]));
    assert_eq!(state["soe"], false);
    assert_eq!(state["settings"]["consent"], Value::Null);
    assert!(!state.to_string().contains("mock-"));
    assert!(!state.to_string().contains("mockId"));
}

#[test]
fn transfers_large_json_and_pcm_and_requires_explicit_clear() {
    let (_app, view, _rx) = window();
    let send = |op: &str, args| invoke(&view, op, args).unwrap();
    send("snapshot", json!({}));
    let text = "练".repeat(4000);
    for _ in 0..24 {
        send("add", json!({"text":text}));
    }
    for bad in [json!({}), json!({"id":false}), json!({"id":""})] {
        assert!(invoke(&view, "remove", bad).is_err());
    }
    let snapshot = send("snapshot", json!({}));
    let saved = snapshot["messages"].as_array().unwrap();
    assert_eq!(saved.len(), 24);
    assert!(saved.iter().all(|m| m["text"] == text));
    let id = send("begin_preview", json!({}));
    let mut wav = VOICE.to_vec();
    wav.resize(320044, 0);
    wav[4..8].copy_from_slice(&320036u32.to_le_bytes());
    wav[40..44].copy_from_slice(&320000u32.to_le_bytes());
    send(
        "preview",
        json!({"id":id,"wav":wav,"progress":"__CHANNEL__:2"}),
    );
    let user = send("confirm_preview", json!({"id":id,"consent":null}));
    let bytes = send("audio", json!({"id":user["id"]}));
    assert_eq!(bytes.as_array().unwrap().len(), wav.len());
    assert!(bytes
        .as_array()
        .unwrap()
        .iter()
        .zip(wav)
        .all(|(a, b)| a == b));
    send("remove", json!({"id":null}));
    assert_eq!(send("snapshot", json!({}))["messages"], json!([]));
}

#[test]
fn delete_during_chat_invalidates_the_reply() {
    let (_app, view, rx) = window();
    invoke(&view, "snapshot", json!({})).unwrap();
    let id = invoke(&view, "add", json!({"text":"Hello"})).unwrap()["id"].clone();
    let other = view.clone();
    let args = json!({"id":id,"progress":"__CHANNEL__:7"});
    let chat = thread::spawn(move || invoke(&other, "stream_chat", args));
    let event = rx.recv_timeout(Duration::from_secs(3)).unwrap();
    assert!(event["delta"].is_string());
    invoke(&view, "remove", json!({"id":id})).unwrap();
    assert_eq!(chat.join().unwrap().unwrap_err(), "任务已取消");
    assert_eq!(
        invoke(&view, "snapshot", json!({})).unwrap()["messages"],
        json!([])
    );
}
