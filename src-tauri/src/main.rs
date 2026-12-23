#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
#[cfg(not(feature = "python-sandbox"))]
mod cloud;
#[cfg(not(feature = "python-sandbox"))]
mod commands;
#[cfg(feature = "python-sandbox")]
mod python;
#[cfg(not(feature = "python-sandbox"))]
mod speech;
#[cfg(not(feature = "python-sandbox"))]
mod store;
#[cfg(not(feature = "python-sandbox"))]
use commands::*;
use tauri::Manager;

fn main() {
    let builder =
        tauri::Builder::default().plugin(tauri_plugin_single_instance::init(|app, _, _| {
            if let Some(window) = app.get_webview_window("main") {
                let _ = window.unminimize();
                let _ = window.set_focus();
            }
        }));
    #[cfg(feature = "python-sandbox")]
    python::run(builder);
    #[cfg(not(feature = "python-sandbox"))]
    builder
        .setup(|app| {
            let root = if cfg!(debug_assertions) {
                std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            } else {
                app.path().resource_dir()?
            };
            let db = store::Store::open(app.path().app_local_data_dir()?)
                .map_err(std::io::Error::other)?;
            app.manage(App {
                db: db.into(),
                speech: speech::Speech::new(root.join("speech")).into(),
                credentials: Default::default(),
                tencent: Default::default(),
                inference: Default::default(),
            });
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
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
        .run(tauri::generate_context!())
        .expect("无法打开练习窗口");
}
