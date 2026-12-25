//! Python 宿主。编译时只注册一套命令，原版的存储与凭据模块不参与构建。
mod host;
mod transport;
mod vault;

use host::Host;
use serde_json::{json, Value};
use tauri::{
    ipc::{Channel, Response},
    Manager, State,
};

type Result<T> = std::result::Result<T, &'static str>;

#[tauri::command]
async fn snapshot(state: State<'_, Host>) -> Result<Value> {
    state.json("snapshot", json!({})).await
}

#[tauri::command]
async fn configure(
    state: State<'_, Host>,
    action: String,
    value: String,
    secret_id: String,
) -> Result<Value> {
    // 隔离窗口仅放行约定的虚拟凭据。正式凭据由 Python 校验。
    let allowed = match action.as_str() {
        "deepseek" => {
            secret_id.is_empty()
                && matches!(value.as_str(), "mock-key" | "mock-new" | "mock-invalid")
        }
        "soe" => secret_id == "mockId" && matches!(value.as_str(), "mock-key" | "mock-new"),
        _ => secret_id.is_empty(),
    };
    if state.isolated() && !allowed {
        return Err("隔离测试仅接受指定的虚拟凭据。");
    }
    state
        .json(
            "configure",
            json!({"action":action,"value":value,"secretId":secret_id}),
        )
        .await
}

#[tauri::command]
async fn add(state: State<'_, Host>, text: String) -> Result<Value> {
    state.json("add", json!({"text":text})).await
}

#[tauri::command]
async fn begin_preview(state: State<'_, Host>) -> Result<Value> {
    state.json("begin_preview", json!({})).await
}

#[tauri::command]
async fn preview(
    state: State<'_, Host>,
    id: String,
    wav: Vec<u8>,
    progress: Channel<Value>,
) -> Result<Value> {
    if wav.is_empty() || wav.len() > 1_920_044 {
        return Err("录音无效，请重新录制。");
    }
    state
        .call("preview", json!({"id":id}), wav, Some(progress))
        .await
        .map(|r| r.0)
}

#[tauri::command]
async fn discard_preview(state: State<'_, Host>, id: String) -> Result<Value> {
    state.json("discard_preview", json!({"id":id})).await
}

#[tauri::command]
async fn confirm_preview(
    state: State<'_, Host>,
    id: String,
    consent: Option<String>,
) -> Result<Value> {
    state
        .json("confirm_preview", json!({"id":id,"consent":consent}))
        .await
}

#[tauri::command]
async fn remove(state: State<'_, Host>, id: Value) -> Result<Value> {
    // 参数必须存在。仅显式 null 代表清空，不能用 Option 接受缺失字段。
    if !(id.is_null() || id.as_str().is_some_and(|s| !s.trim().is_empty())) {
        return Err("参数无效。");
    }
    state.json("remove", json!({"id":id})).await
}

#[tauri::command]
async fn stream_chat(
    state: State<'_, Host>,
    id: String,
    progress: Channel<Value>,
) -> Result<Value> {
    state
        .call("stream_chat", json!({"id":id}), vec![], Some(progress))
        .await
        .map(|r| r.0)
}

#[tauri::command]
async fn sentence_audio(state: State<'_, Host>, id: String, index: usize) -> Result<Response> {
    state
        .audio("sentence_audio", json!({"id":id,"index":index}))
        .await
}

#[tauri::command]
async fn audio(state: State<'_, Host>, id: String) -> Result<Response> {
    state.audio("audio", json!({"id":id})).await
}

#[tauri::command]
async fn example(state: State<'_, Host>, id: String) -> Result<Response> {
    state.audio("example", json!({"id":id})).await
}

#[tauri::command]
async fn finish_audio(state: State<'_, Host>, id: String, failed: bool) -> Result<Value> {
    state
        .json("finish_audio", json!({"id":id,"failed":failed}))
        .await
}

#[tauri::command]
async fn process(state: State<'_, Host>, id: String, stage: String) -> Result<Value> {
    state.json("process", json!({"id":id,"stage":stage})).await
}

fn register<R: tauri::Runtime>(builder: tauri::Builder<R>) -> tauri::Builder<R> {
    builder.invoke_handler(tauri::generate_handler![
        snapshot,
        configure,
        add,
        begin_preview,
        preview,
        discard_preview,
        confirm_preview,
        remove,
        audio,
        example,
        stream_chat,
        sentence_audio,
        finish_audio,
        process
    ])
}

#[cfg(feature = "python-candidate")]
fn isolated_mode(args: &[std::ffi::OsString]) -> Option<bool> {
    match args {
        [] => Some(false),
        [arg] if arg == "--isolated-test" => Some(true),
        _ => None,
    }
}

pub fn run(builder: tauri::Builder<tauri::Wry>) {
    #[cfg(feature = "python-candidate")]
    let Some(isolated) = isolated_mode(&std::env::args_os().skip(1).collect::<Vec<_>>()) else {
        std::process::exit(2);
    };
    #[cfg(not(feature = "python-candidate"))]
    let isolated = true;
    let mut context = tauri::generate_context!();
    if isolated {
        let config = context.config_mut();
        config.identifier.push_str(".sandbox");
        let main = &mut config.app.windows[0];
        main.title = "SpeakingPractice · Python 隔离测试 · 模拟回复，退出即清空".into();
        main.decorations = true;
    }
    register(builder)
        .setup(move |app| {
            #[cfg(feature = "python-candidate")]
            {
                let data = if isolated {
                    None
                } else {
                    Some(app.path().app_local_data_dir()?)
                };
                app.manage(Host::packaged(app.path().resource_dir()?, data)?);
            }
            #[cfg(not(feature = "python-candidate"))]
            app.manage(Host::default());
            Ok(())
        })
        .build(context)
        .expect("无法打开口语练习窗口")
        .run(|app, event| {
            if matches!(event, tauri::RunEvent::Exit) {
                tauri::async_runtime::block_on(app.state::<Host>().shutdown());
            }
        });
}

#[cfg(test)]
mod tests;
