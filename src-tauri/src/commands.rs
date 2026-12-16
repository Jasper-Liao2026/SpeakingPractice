use crate::{
    cloud,
    speech::Speech,
    store::{Job, Message, Outcome, Store, GONE},
};
use serde_json::{json, Value};
use std::sync::{Arc, Mutex, MutexGuard};
use tauri::State;
use tokio::sync::{oneshot, Mutex as AsyncMutex};
use uuid::Uuid;

pub struct App {
    pub db: Mutex<Store>,
    pub speech: Arc<Speech>,
    pub credentials: AsyncMutex<()>,
    pub tencent: AsyncMutex<()>,
    pub inference: [Arc<AsyncMutex<()>>; 3],
}

impl App {
    fn store(&self) -> Outcome<MutexGuard<'_, Store>> {
        self.db.lock().map_err(|_| "请重启应用后重试。".into())
    }
}
#[tauri::command]
pub fn snapshot(state: State<App>) -> Outcome<Value> {
    let mut data = state.store()?.snapshot()?;
    data["deepseek"] = json!(cloud::configured("deepseek")?);
    data["soe"] = json!(cloud::configured("soe")?);
    Ok(data)
}
#[tauri::command]
pub async fn configure(
    state: State<'_, App>,
    action: String,
    value: String,
    secret_id: String,
) -> Outcome<Option<Message>> {
    let _lock = match action.as_str() {
        "test" | "clearKey" | "deepseek" => Some(state.credentials.lock().await),
        "soe" | "clearSoe" | "disable" | "enable" => Some(state.tencent.lock().await),
        _ => None,
    };
    match action.as_str() {
        "test" => cloud::test().await?,
        "deepseek" => cloud::save("deepseek", &value, "").await?,
        "soe" => {
            state.store()?.revoke()?;
            cloud::save("soe", &value, &secret_id).await?;
        }
        "disable" => state.store()?.revoke()?,
        "clearSoe" => {
            state.store()?.revoke()?;
            cloud::clear("soe")?;
        }
        "clearKey" => cloud::clear("deepseek")?,
        "enable" if !cloud::configured("soe")? => return Err("请先保存腾讯云凭据。".into()),
        "level" | "english" | "topic" | "enable" => {}
        _ => return Err("设置项无效。".into()),
    }
    let mut db = state.store()?;
    let mut settings = db.settings()?;
    match action.as_str() {
        "level" if matches!(value.as_str(), "A1" | "B1" | "C1") => settings.level = value,
        "english" => settings.english = value == "true",
        "topic" => settings.topic += 1,
        "enable" if settings.consent.is_none() => {
            settings.consent = Some(Uuid::new_v4().to_string())
        }
        _ => {}
    }
    db.configure(&settings, matches!(action.as_str(), "deepseek" | "test"))
}

#[tauri::command]
pub fn add(state: State<App>, text: String) -> Outcome<Message> {
    state.store()?.add(text, None, None)
}

#[tauri::command]
pub fn begin_preview(state: State<App>) -> Outcome<String> {
    Ok(state.store()?.begin_preview())
}

#[tauri::command]
pub fn discard_preview(state: State<App>, id: String) -> Outcome<()> {
    state.store()?.discard_preview(&id);
    Ok(())
}

#[tauri::command]
pub async fn preview(
    state: State<'_, App>,
    id: String,
    wav: Vec<u8>,
    progress: tauri::ipc::Channel<String>,
) -> Outcome<Option<String>> {
    let slot = state.inference[0].clone().lock_owned().await;
    state.store()?.pending_preview(&id)?;
    let speech = state.speech.clone();
    let (detected, wav) = offline(move || {
        let _slot = slot;
        Ok((speech.detect(&wav)?, wav))
    })
    .await?;
    if !detected {
        state.store()?.discard_preview(&id);
        return Ok(None);
    }
    let slot = state.inference[1].clone().lock_owned().await;
    state.store()?.pending_preview(&id)?;
    let speech = state.speech.clone();
    let (text, wav) = offline(move || {
        let _slot = slot;
        let text = speech.transcribe_progress(&wav, |s| {
            let _ = progress.send(s);
        })?;
        Ok((text, wav))
    })
    .await?;
    state.store()?.finish_preview(&id, wav, text.clone())?;
    Ok(Some(text))
}

#[tauri::command]
pub fn confirm_preview(state: State<App>, id: String, consent: Option<String>) -> Outcome<Message> {
    state.store()?.confirm(&id, consent)
}
#[tauri::command]
pub fn remove(state: State<App>, id: Option<String>) -> Outcome<()> {
    state.store()?.remove(id.as_deref())
}
#[tauri::command]
pub fn audio(state: State<App>, id: String) -> Outcome<tauri::ipc::Response> {
    let db = state.store()?;
    Ok(tauri::ipc::Response::new(db.audio(&db.require(&id)?)?))
}

async fn offline<T: Send + 'static>(
    task: impl FnOnce() -> Outcome<T> + Send + 'static,
) -> Outcome<T> {
    tauri::async_runtime::spawn_blocking(task)
        .await
        .map_err(|_| "本地模型运行中断，请重试。")?
}

#[tauri::command]
pub async fn example(state: State<'_, App>, id: String) -> Outcome<tauri::ipc::Response> {
    let speech = state.speech.clone();
    let text = state
        .store()?
        .require(&id)?
        .report
        .and_then(|r| r["rewrite"].as_str().map(str::to_owned))
        .ok_or(GONE)?;
    let slot = state.inference[2].clone().lock_owned().await;
    state.store()?.require(&id)?;
    let wav = offline(move || {
        let _slot = slot;
        speech.synthesize(&text)
    })
    .await?;
    state.store()?.require(&id)?;
    Ok(tauri::ipc::Response::new(wav))
}

enum Output {
    Text(String),
    Report(Value),
    Audio(Vec<u8>),
    Detected(bool),
}

async fn execute(state: &App, msg: &Message, stage: &str) -> Outcome<Output> {
    let speech = state.speech.clone();
    let slot = match stage {
        "detect" => Some(state.inference[0].clone().lock_owned().await),
        "transcribe" => Some(state.inference[1].clone().lock_owned().await),
        "synthesize" => Some(state.inference[2].clone().lock_owned().await),
        _ => None,
    };
    match stage {
        "detect" | "transcribe" | "soe" => {
            let wav = state.store()?.audio(msg)?;
            match stage {
                "detect" => offline(move || {
                    let _slot = slot;
                    speech.detect(&wav)
                })
                .await
                .map(Output::Detected),
                "transcribe" => offline(move || {
                    let _slot = slot;
                    speech.transcribe(&wav)
                })
                .await
                .and_then(|s| {
                    if s.trim().is_empty() {
                        Err("未能识别英语，请重试转写。".into())
                    } else {
                        Ok(Output::Text(s))
                    }
                }),
                _ => cloud::soe(&wav, || {
                    let db = state.store()?;
                    if msg.consent != db.settings()?.consent || db.get(&msg.id)?.is_none() {
                        return Err(GONE.into());
                    }
                    Ok(())
                })
                .await
                .map(Output::Report),
            }
        }
        "synthesize" => {
            let text = msg.text.clone();
            offline(move || {
                let _slot = slot;
                speech.synthesize(&text)
            })
            .await
            .map(Output::Audio)
        }
        "translate" => cloud::translate(&msg.text).await.map(Output::Text),
        "chat" | "analyze" => {
            let history = state.store()?.history(&msg.id)?;
            if stage == "chat" {
                let level = state.store()?.settings()?.level;
                cloud::chat(&level, &history, &msg.text)
                    .await
                    .map(Output::Text)
            } else {
                cloud::analyze(&history, &msg.text)
                    .await
                    .map(Output::Report)
            }
        }
        _ => Err(GONE.into()),
    }
}
fn eligible(msg: &Message, stage: &str, consent: Option<String>) -> bool {
    let assistant = msg.role == "assistant";
    match stage {
        "detect" => msg.voice && !msg.detected,
        "transcribe" => msg.detected && msg.text.is_empty(),
        "soe" => {
            msg.detected
                && msg.consent.is_some()
                && msg.consent == consent
                && msg
                    .scores
                    .as_ref()
                    .is_none_or(|v| v["accuracy"].is_null() || v["fluency"].is_null())
        }
        "chat" => !assistant && !msg.replied && !msg.text.is_empty(),
        "analyze" => {
            msg.voice
                && !msg.text.is_empty()
                && msg.report.as_ref().is_none_or(|v| v["partial"] == true)
        }
        "translate" => assistant && msg.translation.is_none(),
        "synthesize" => assistant && !msg.audio,
        _ => false,
    }
}

fn merge_scores(previous: &Option<Value>, mut incoming: Value, language: bool) -> Value {
    let fields = if language {
        ["grammar", "structure"]
    } else {
        ["accuracy", "fluency"]
    };
    if let Some(old) = previous {
        for field in fields {
            let valid = if language {
                old[field]["score"].is_number()
            } else {
                old[field].is_number()
            };
            if valid {
                incoming[field] = old[field].clone()
            }
        }
        if language {
            if incoming["rewrite"] == "" {
                incoming["rewrite"] = old["rewrite"].clone();
            }
            if old["badIssues"] != true
                && (incoming["badIssues"] == true || incoming["issues"] == json!([]))
            {
                incoming["issues"] = old["issues"].clone();
                incoming["badIssues"] = json!(false);
            }
            incoming["partial"] = json!(
                incoming["grammar"]["invalid"] == true
                    || incoming["structure"]["invalid"] == true
                    || incoming["badIssues"] == true
                    || (incoming["rewrite"] == ""
                        && fields.iter().any(|f| incoming[f]["score"].is_number()))
            );
        }
    }
    incoming
}

#[tauri::command]
pub async fn process(state: State<'_, App>, id: String, stage: String) -> Outcome<Option<Message>> {
    let key = (id.clone(), stage.clone());
    let version = Uuid::new_v4();
    let (cancel, stop) = oneshot::channel();
    let msg = {
        let mut db = state.store()?;
        let msg = db.require(&id)?;
        if !eligible(&msg, &stage, db.settings()?.consent) || db.jobs.contains_key(&key) {
            return Err(GONE.into());
        }
        db.jobs.insert(
            key.clone(),
            Job {
                version,
                _cancel: cancel,
            },
        );
        msg
    };
    let result = tokio::select! {
        biased;
        _=stop=>return Err(GONE.into()),
        result=execute(&state,&msg,&stage)=>result,
    };
    let mut db = state.store()?;
    if !db.jobs.get(&key).is_some_and(|job| job.version == version) {
        return Err(GONE.into());
    }
    db.jobs.remove(&key);
    let mut current = db.require(&id)?;
    current.errors.remove(&stage);
    match result {
        Err(error) => {
            current.errors.insert(stage, error.clone());
            db.update(&current)?;
            return Err(error);
        }
        Ok(Output::Detected(false)) => {
            db.remove(Some(&id))?;
            return Err("未检测到有效人声，请重新录制。".into());
        }
        Ok(Output::Detected(true)) => current.detected = true,
        Ok(Output::Text(text)) if stage == "chat" => return db.reply(&mut current, text).map(Some),
        Ok(Output::Text(text)) if stage == "translate" => current.translation = Some(text),
        Ok(Output::Text(text)) => current.text = text,
        Ok(Output::Audio(bytes)) => db.write_audio(&mut current, &bytes)?,
        Ok(Output::Report(report)) if stage == "soe" => {
            current.scores = Some(merge_scores(&current.scores, report, false))
        }
        Ok(Output::Report(report)) => {
            current.report = Some(merge_scores(&current.report, report, true))
        }
    }
    db.update(&current)?;
    Ok(Some(current))
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn merge_retry_preserves_valid_feedback() {
        let previous =
            json!({"grammar":{"score":70},"issues":[{"quote":"go"}],"rewrite":"I went."});
        let retry = json!({"structure":{"score":90},"grammar":{"invalid":true},"issues":[],"rewrite":"","partial":true});
        let merged = merge_scores(&Some(previous), retry, true);
        assert_eq!(merged["issues"][0]["quote"], "go");
        assert_eq!(merged["rewrite"], "I went.");
        assert_eq!(merged["partial"], false);
    }
    #[test]
    fn requires_detection_and_current_consent() {
        let mut m = Message::new(1, "user", String::new());
        m.voice = true;
        m.consent = Some("v1".into());
        assert!(!eligible(&m, "soe", m.consent.clone()));
        assert!(!eligible(&m, "chat", None));
        m.detected = true;
        assert!(!eligible(&m, "soe", None));
        assert!(!eligible(&m, "soe", Some("v2".into())));
        assert!(eligible(&m, "soe", m.consent.clone()));
        assert!(eligible(&m, "transcribe", None));
        assert!(!eligible(&m, "analyze", None));
        let scores = merge_scores(
            &Some(json!({"accuracy":0,"fluency":null})),
            json!({"accuracy":null,"fluency":82}),
            false,
        );
        assert_eq!(scores, json!({"accuracy":0,"fluency":82}));
    }
}
