fn main() {
    println!("cargo:rerun-if-changed=../scripts/speech-worker.cjs");
    let worker = std::fs::read("../scripts/speech-worker.cjs").expect("缺少语音处理脚本");
    let bundled = "speech/speech-worker.cjs";
    if std::path::Path::new("speech").is_dir()
        && std::fs::read(bundled).ok().as_ref() != Some(&worker)
    {
        std::fs::write(bundled, worker).expect("无法更新本地语音处理脚本");
    }
    tauri_build::build()
}
