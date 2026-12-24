//! T015 用旧命令实际产生的输入与可观察结果驱动第二个独立目录的 Python 会话。
use super::*;
use std::{
    cell::RefCell,
    process::{Command, Stdio},
};

tokio::task_local! {
    static REQUESTS: RefCell<Vec<Value>>;
}

// 只计入这一条测试任务，不影响并行执行的 T001 冻结契约。
pub(super) fn record(request: Value) -> Option<usize> {
    REQUESTS
        .try_with(|calls| {
            let mut calls = calls.borrow_mut();
            calls.push(request.clone());
            calls.iter().filter(|v| v[0] == request[0]).count()
        })
        .ok()
}

#[test]
fn compare_isolated_sessions() -> Outcome<()> {
    let root = tempfile::tempdir().unwrap();
    let open = || -> Outcome<_> {
        let app = tauri::test::mock_app();
        app.manage(App {
            db: Store::open(root.path().to_owned())?.into(),
            speech: speech::Speech.into(),
            credentials: Default::default(),
            tencent: Default::default(),
            inference: Default::default(),
        });
        Ok(app)
    };
    let mut steps = vec![];
    macro_rules! step {
        ($op:literal, $args:expr, $value:expr) => {{
            let result = json!($value);
            let sent = REQUESTS.with(|calls| calls.borrow().len());
            steps.push(json!({"op":$op,"args":$args,"result":result,"sent":sent}));
        }};
    }
    macro_rules! denied {
        ($op:literal, $args:expr, $value:expr) => {{
            let args = $args;
            let Err(error) = $value else {
                panic!("操作应被拒绝");
            };
            let sent = REQUESTS.with(|calls| calls.borrow().len());
            steps.push(json!({"op":$op,"args":args,"error":error,"sent":sent}));
        }};
    }
    let requests = tauri::async_runtime::block_on(REQUESTS.scope(RefCell::default(), async {
        let app = open()?;
        let state = || app.state::<App>();
        let configure_action =
            |action: &str| configure(state(), action.into(), "".into(), "".into());
        step!("snapshot", json!({}), snapshot(state())?);
        step!(
            "configure",
            json!({"action":"enable","value":"","secretId":""}),
            configure_action("enable").await?
        );
        let settings = snapshot(state())?;
        let consent = settings["settings"]["consent"].as_str().unwrap().to_owned();
        step!("snapshot", json!({}), settings);
        let draft = begin_preview(state())?;
        step!("begin_preview", json!({}), draft);
        let (channel, events) = progress();
        let text = preview(state(), draft.clone(), wav(16000), channel).await?;
        step!("preview", json!({"id":draft}), text);
        steps.last_mut().unwrap()["events"] = json!(events.try_iter().collect::<Vec<_>>());
        step!("snapshot", json!({}), snapshot(state())?);
        let voice = confirm_preview(state(), draft.clone(), Some(consent.clone()))?;
        step!(
            "confirm_preview",
            json!({"id":draft,"consent":consent}),
            voice
        );
        denied!(
            "confirm_preview",
            json!({"id":draft,"consent":consent}),
            confirm_preview(state(), draft, Some(consent))
        );
        for stage in ["analyze", "soe"] {
            step!(
                "process",
                json!({"id":voice.id,"stage":stage}),
                process(state(), voice.id.clone(), stage.into()).await?
            );
        }
        step!(
            "example",
            json!({"id":voice.id}),
            audio_sample(example(state(), voice.id.clone()).await?, 24000)
        );
        let mut reply = String::new();
        for turn in 0..2 {
            let user = if turn == 0 {
                voice.clone()
            } else {
                let row = add(state(), "然后呢？".into())?;
                step!("add", json!({"text":row.text}), row);
                denied!(
                    "process",
                    json!({"id":row.id,"stage":"analyze"}),
                    process(state(), row.id.clone(), "analyze".into()).await
                );
                let (channel, events) = progress();
                denied!(
                    "stream_chat",
                    json!({"id":row.id}),
                    stream_chat(state(), row.id.clone(), channel).await
                );
                steps.last_mut().unwrap()["events"] = json!(events.try_iter().collect::<Vec<_>>());
                step!("snapshot", json!({}), snapshot(state())?);
                row
            };
            let (channel, events) = progress();
            let answer = stream_chat(state(), user.id.clone(), channel).await?;
            reply = answer["id"].as_str().unwrap().to_owned();
            step!("stream_chat", json!({"id":user.id}), answer);
            steps.last_mut().unwrap()["events"] = json!(events.try_iter().collect::<Vec<_>>());
            if turn == 0 {
                step!(
                    "sentence_audio",
                    json!({"id":reply,"index":0}),
                    audio_sample(sentence_audio(state(), reply.clone(), 0).await?, 24000)
                );
                step!(
                    "finish_audio",
                    json!({"id":reply,"failed":false}),
                    finish_audio(state(), reply.clone(), false)?
                );
                step!(
                    "process",
                    json!({"id":reply,"stage":"translate"}),
                    process(state(), reply.clone(), "translate".into()).await?
                );
            } else {
                denied!(
                    "finish_audio",
                    json!({"id":reply,"failed":true}),
                    finish_audio(state(), reply.clone(), true)
                );
                step!("snapshot", json!({}), snapshot(state())?);
                step!(
                    "process",
                    json!({"id":reply,"stage":"synthesize"}),
                    process(state(), reply.clone(), "synthesize".into()).await?
                );
            }
        }
        step!(
            "configure",
            json!({"action":"disable","value":"","secretId":""}),
            configure_action("disable").await?
        );
        denied!(
            "process",
            json!({"id":voice.id,"stage":"soe"}),
            process(state(), voice.id.clone(), "soe".into()).await
        );
        step!("snapshot", json!({}), snapshot(state())?);
        // 先关闭旧连接，再重新打开同一个临时库，检查回听和删除。
        drop(app);
        let app = open()?;
        let state = || app.state::<App>();
        step!("reopen", json!({}), snapshot(state())?);
        step!(
            "audio",
            json!({"id":voice.id}),
            audio_sample(audio(state(), voice.id.clone())?, 16000)
        );
        step!(
            "audio",
            json!({"id":reply}),
            audio_sample(audio(state(), reply.clone())?, 24000)
        );
        step!(
            "remove",
            json!({"id":voice.id}),
            remove(state(), Some(voice.id.clone()))?
        );
        step!("snapshot", json!({}), snapshot(state())?);
        step!("remove", json!({"id":null}), remove(state(), None)?);
        step!("snapshot", json!({}), snapshot(state())?);
        Ok::<_, String>(REQUESTS.with(|calls| calls.take()))
    }))?;
    assert_eq!(
        requests
            .iter()
            .map(|r| r[0].as_str().unwrap())
            .collect::<Vec<_>>(),
        ["analyze", "soe", "chat", "translate", "chat", "chat"]
    );
    let mut trace = json!({"steps":steps,"requests":requests});
    normalize(&mut trace, &mut HashMap::new());
    let backend = Path::new(env!("CARGO_MANIFEST_DIR")).join("../backend");
    let mut python = Command::new(backend.join(".venv/Scripts/python.exe"))
        .args(["-I", "-B"])
        .arg(backend.join("tests/compare_session.py"))
        .stdin(Stdio::piped())
        .spawn()
        .unwrap();
    serde_json::to_writer(python.stdin.take().unwrap(), &trace).unwrap();
    assert!(python.wait().unwrap().success());
    Ok(())
}
