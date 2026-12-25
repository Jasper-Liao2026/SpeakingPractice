//! T001 直接调用旧版命令。仅替换云端、凭据和模型，绝不启动正式应用。
#[path = "../src/commands.rs"]
mod commands;
#[cfg(feature = "python-sandbox")]
#[path = "baseline/rollback.rs"]
mod rollback;
#[cfg(feature = "python-sandbox")]
#[path = "baseline/session.rs"]
mod session;
#[path = "../src/store.rs"]
mod store;

use commands::*;
use serde_json::{json, Value};
use std::{collections::HashMap, fs, path::Path, sync::mpsc};
use store::{Outcome, Store, GONE};
use tauri::{
    ipc::{Channel, InvokeResponseBody, IpcResponse},
    Manager,
};
use uuid::Uuid;

mod cloud {
    use super::*;
    pub enum ChatEvent {
        Delta(String),
        Sentence(String),
    }
    pub fn configured(_: &str) -> Outcome<bool> {
        Ok(true)
    }
    pub async fn test() -> Outcome<()> {
        Ok(())
    }
    pub async fn save(_: &str, _: &str, _: &str) -> Outcome<()> {
        unreachable!()
    }
    pub fn clear(_: &str) -> Outcome<()> {
        unreachable!()
    }
    pub async fn soe(_wav: &[u8], check: impl Fn() -> Outcome<()>) -> Outcome<Value> {
        check()?;
        #[cfg(feature = "python-sandbox")]
        session::record(json!(["soe", _wav.len() - 44]));
        Ok(json!({"accuracy":0,"fluency":null}))
    }
    pub async fn chat(
        _level: &str,
        _history: &[(String, String)],
        _text: &str,
        mut emit: impl FnMut(ChatEvent),
    ) -> Outcome<String> {
        emit(ChatEvent::Delta("Pretty ".into()));
        #[cfg(feature = "python-sandbox")]
        if session::record(json!(["chat", _level, _history, _text])) == Some(2) {
            return Err("Mia 的回复中断，内容未完成。请重试回复。".into());
        }
        emit(ChatEvent::Delta("good!".into()));
        emit(ChatEvent::Sentence("Pretty good!".into()));
        Ok("Pretty good!".into())
    }
    pub async fn translate(_text: &str) -> Outcome<String> {
        #[cfg(feature = "python-sandbox")]
        session::record(json!(["translate", _text]));
        Ok("很好！".into())
    }
    pub async fn analyze(_history: &[(String, String)], _text: &str) -> Outcome<Value> {
        #[cfg(feature = "python-sandbox")]
        if session::record(json!(["analyze", _history, _text])).is_some() {
            // T015 使用旧版解析缺项时的结果，T001 保持原先直接返回的报告。
            return Ok(json!({"grammar":{"score":0,"reason":"示例"},
                "structure":{"score":null,"reason":"评测失败，请重试","invalid":true},
                "partial":true,"issues":[],"rewrite":"I went shopping."}));
        }
        Ok(
            json!({"grammar":{"score":0,"reason":"示例"},"structure":{"score":null,"reason":"示例","invalid":true},
            "partial":true,"badIssues":false,"issues":[],"rewrite":"I went shopping."}),
        )
    }
}

// 合成短方波仅用于逐字节比较通信与存储。模型输出另行测量。
fn wav(rate: u32) -> Vec<u8> {
    let mut buf = b"RIFF\0\0\0\0WAVEfmt \x10\0\0\0\x01\0\x01\0".to_vec();
    buf.extend(rate.to_le_bytes());
    buf.extend((rate * 2).to_le_bytes());
    buf.extend(b"\x02\0\x10\0data");
    let bytes = rate / 5;
    buf.extend(bytes.to_le_bytes());
    for i in 0..bytes / 2 {
        buf.extend((if i % 40 < 20 { 512i16 } else { -512 }).to_le_bytes());
    }
    buf[4..8].copy_from_slice(&(bytes + 36).to_le_bytes());
    buf
}

mod speech {
    use super::*;
    pub struct Speech;
    impl Speech {
        pub fn detect(&self, data: &[u8]) -> Outcome<bool> {
            Ok(data[44..].iter().any(|b| *b != 0))
        }
        pub fn transcribe_progress(
            &self,
            data: &[u8],
            mut progress: impl FnMut(String),
        ) -> Outcome<String> {
            progress("I go".into());
            self.transcribe(data)
        }
        pub fn transcribe(&self, _: &[u8]) -> Outcome<String> {
            Ok("I go shopping.".into())
        }
        pub fn synthesize(&self, _: &str) -> Outcome<Vec<u8>> {
            Ok(wav(24000))
        }
    }
}

fn progress<T>() -> (Channel<T>, mpsc::Receiver<Value>) {
    let (tx, rx) = mpsc::channel();
    (
        Channel::new(move |frame| {
            tx.send(frame.deserialize::<Value>()?).unwrap();
            Ok(())
        }),
        rx,
    )
}

fn audio_sample(response: tauri::ipc::Response, rate: u32) -> Value {
    let InvokeResponseBody::Raw(bytes) = response.body().unwrap() else {
        panic!("未返回二进制")
    };
    assert_eq!(bytes, wav(rate));
    json!({"wav":format!("{rate}.wav"),"bytes":bytes.len()})
}

// 只归一化运行时生成的 UUID，所有引用必须一致。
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

#[test]
fn old_commands_and_upgrade_fixture() -> Outcome<()> {
    let root = tempfile::tempdir().unwrap();
    let db = Store::open(root.path().to_owned())?;
    let app = tauri::test::mock_app();
    app.manage(App {
        db: db.into(),
        speech: speech::Speech.into(),
        credentials: Default::default(),
        tencent: Default::default(),
        inference: Default::default(),
    });
    let state = || app.state::<App>();
    let mut cases = vec![];
    macro_rules! record {
        ($name:literal,$args:expr,$result:expr) => {
            cases.push(json!({"command":$name,"args":$args,"result":$result}))
        };
    }
    let final_snapshot = tauri::async_runtime::block_on(async {
        record!("snapshot", json!({}), snapshot(state())?);
        let config = |a: &str| configure(state(), a.to_owned(), String::new(), String::new());
        let greet = config("test").await?.unwrap();
        record!(
            "configure",
            json!({"action":"test","value":"","secretId":""}),
            greet
        );
        let second = config("test").await?;
        assert!(second.is_none());
        record!(
            "configure",
            json!({"action":"test","value":"","secretId":""}),
            second
        );
        let invalid = config("unknown").await.err().unwrap();
        cases.push(json!({"command":"configure","args":{"action":"unknown","value":"","secretId":""},"error":invalid}));
        record!(
            "configure",
            json!({"action":"enable","value":"","secretId":""}),
            config("enable").await?
        );
        let enabled = snapshot(state())?;
        record!("snapshot", json!({}), enabled);
        let consent = enabled["settings"]["consent"].as_str().unwrap().to_owned();
        let discarded = begin_preview(state())?;
        record!("begin_preview", json!({}), discarded);
        let id = begin_preview(state())?;
        record!("begin_preview", json!({}), id);
        discard_preview(state(), discarded.clone())?;
        record!("discard_preview", json!({"id":discarded}), Value::Null);
        let (channel, rx) = progress();
        let text = preview(state(), id.clone(), wav(16000), channel).await?;
        assert_eq!(text.as_deref(), Some("I go shopping."));
        assert_eq!(snapshot(state())?["messages"].as_array().unwrap().len(), 1);
        record!(
            "preview",
            json!({"id":id,"wav":"16000.wav","progress":"Channel"}),
            text
        );
        cases.last_mut().unwrap()["events"] = json!(rx.try_iter().collect::<Vec<_>>());
        let voice = confirm_preview(state(), id.clone(), Some(consent.clone()))?;
        record!("confirm_preview", json!({"id":id,"consent":consent}), voice);
        let duplicate = confirm_preview(state(), id.clone(), None).err().unwrap();
        assert_eq!(duplicate, GONE);
        cases.push(
            json!({"command":"confirm_preview","args":{"id":id,"consent":null},"error":duplicate}),
        );
        for stage in ["analyze", "soe"] {
            let msg = process(state(), voice.id.clone(), stage.into()).await?;
            record!("process", json!({"id":voice.id,"stage":stage}), msg);
        }
        record!(
            "configure",
            json!({"action":"disable","value":"","secretId":""}),
            config("disable").await?
        );
        let revoked = process(state(), voice.id.clone(), "soe".into())
            .await
            .unwrap_err();
        assert_eq!(revoked, GONE);
        cases.push(
            json!({"command":"process","args":{"id":voice.id,"stage":"soe"},"error":revoked}),
        );
        record!(
            "audio",
            json!({"id":voice.id}),
            audio_sample(audio(state(), voice.id.clone())?, 16000)
        );
        record!(
            "example",
            json!({"id":voice.id}),
            audio_sample(example(state(), voice.id.clone()).await?, 24000)
        );
        let invalid = add(state(), " ".into()).err().unwrap();
        cases.push(json!({"command":"add","args":{"text":" "},"error":invalid}));
        let msg = add(state(), "今天过得怎么样？".into())?;
        record!("add", json!({"text":msg.text}), msg);
        let (channel, rx) = progress();
        let reply = stream_chat(state(), msg.id.clone(), channel).await?;
        let rid = reply["id"].as_str().unwrap().to_owned();
        assert_ne!(rid, msg.id);
        record!(
            "stream_chat",
            json!({"id":msg.id,"progress":"Channel"}),
            reply
        );
        cases.last_mut().unwrap()["events"] = json!(rx.try_iter().collect::<Vec<_>>());
        record!(
            "sentence_audio",
            json!({"id":rid,"index":0}),
            audio_sample(sentence_audio(state(), rid.clone(), 0).await?, 24000)
        );
        let repeated = sentence_audio(state(), rid.clone(), 0).await.err().unwrap();
        assert_eq!(repeated, GONE);
        cases
            .push(json!({"command":"sentence_audio","args":{"id":rid,"index":0},"error":repeated}));
        finish_audio(state(), rid.clone(), false)?;
        record!(
            "finish_audio",
            json!({"id":rid,"failed":false}),
            Value::Null
        );
        remove(state(), Some(msg.id.clone()))?;
        record!("remove", json!({"id":msg.id}), Value::Null);
        record!(
            "configure",
            json!({"action":"topic","value":"","secretId":""}),
            config("topic").await?
        );
        record!("snapshot", json!({}), snapshot(state())?);
        let mut legacy =
            state()
                .db
                .lock()
                .unwrap()
                .add("legacy".into(), Some(&wav(16000)), None)?;
        legacy.detected = false;
        legacy.text.clear();
        state().db.lock().unwrap().update(&legacy)?;
        add(state(), "练习".repeat(2000))?;
        snapshot(state())
    })?;
    drop(app);
    let mut reopened = Store::open(root.path().to_owned())?;
    let actual = reopened.snapshot()?;
    assert_eq!(actual["messages"], final_snapshot["messages"]);
    assert_eq!(actual["settings"], final_snapshot["settings"]);
    assert_eq!(actual["settings"]["consent"], Value::Null);
    assert_eq!(actual["messages"].as_array().unwrap().len(), 5);
    assert_eq!(fs::read_dir(root.path().join("audio")).unwrap().count(), 3);
    drop(reopened);
    let mut fixture = json!(cases);
    normalize(&mut fixture, &mut HashMap::new());
    let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../specs/002-python-backend/baseline");
    let path = dir.join("commands.json");
    if std::env::var("SP_CAPTURE_BASELINE").as_deref() == Ok("1") {
        let sample = tempfile::Builder::new().suffix(".json").tempfile().unwrap();
        fs::write(
            sample.path(),
            serde_json::to_string_pretty(&fixture).unwrap() + "\n",
        )
        .unwrap();
        let (_, output) = sample.keep().unwrap();
        println!("待比较的契约 {}", output.display());
        return Ok(());
    }
    let expected: Value = serde_json::from_slice(&fs::read(path).unwrap()).unwrap();
    assert_eq!(fixture, expected);
    for rate in [16000, 24000] {
        assert_eq!(
            fs::read(dir.join(format!("{rate}.wav"))).unwrap(),
            wav(rate)
        );
    }
    #[cfg(feature = "python-sandbox")]
    {
        let backend = Path::new(env!("CARGO_MANIFEST_DIR")).join("../backend");
        let run = |mode: &str| {
            let status = std::process::Command::new(backend.join(".venv/Scripts/python.exe"))
                .args(["-I", "-B"])
                .arg(backend.join("tests/upgrade.py"))
                .arg(root.path())
                .arg(mode)
                .status()
                .unwrap();
            assert!(status.success());
        };
        run("inspect");
        let mut older = Store::open(root.path().to_owned())?;
        assert_eq!(older.snapshot()?, actual);
        drop(older);
        if std::env::var("SP_KEEP_FIXTURE").as_deref() != Ok("1") {
            run("write");
            let mut older = Store::open(root.path().to_owned())?;
            let snapshot = older.snapshot()?;
            let items = snapshot["messages"].as_array().unwrap();
            assert_eq!(items.len(), 5);
            assert_eq!(items[4]["text"], "From Python");
            let added = older.require(items[4]["id"].as_str().unwrap())?;
            assert_eq!(older.audio(&added)?, wav(16000));
            assert_eq!(snapshot["settings"]["consent"], Value::Null);
            assert_eq!(snapshot["settings"]["level"], "C1");
            assert!(!items
                .iter()
                .any(|m| m["voice"] == true && m["detected"] == false));
            older.add("From Rust".to_owned(), None, None)?;
            drop(older);
            run("reopen");
        }
    }
    if std::env::var("SP_KEEP_FIXTURE").as_deref() == Ok("1") {
        println!("隔离样本 {}", root.keep().display());
    }
    Ok(())
}
