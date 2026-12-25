//! T018 按次交接同一临时库。旧版本只使用 Store，绝不启动桌面程序。
use super::*;
use std::process::{Command, Stdio};

#[test]
#[ignore = "需先构建并校验 T016 候选 MSI"]
fn frozen_rollback() -> Outcome<()> {
    let temp = tempfile::Builder::new()
        .prefix("SP-T018-中文 ")
        .tempdir()
        .unwrap();
    let root = temp.path().join("com.jasperliao.speakingpractice");
    let open = || Store::open(root.clone());
    let backend = Path::new(env!("CARGO_MANIFEST_DIR")).join("../backend");
    let mut slots = json!(["deepseek", "soe"]);
    let mut handoff = |stage: &str, mut old: Store| -> Outcome<Value> {
        let input = json!({"stage":stage,"snapshot":old.snapshot()?,"slots":slots});
        drop(old);
        if stage == "incompatible" {
            rusqlite::Connection::open(root.join("chat.sqlite3"))
                .unwrap()
                .execute_batch("CREATE TABLE unexpected(id INTEGER);")
                .unwrap();
            let orphan = format!("{}.wav", Uuid::new_v4());
            fs::write(root.join("audio").join(orphan), wav(16000)).unwrap();
        }
        let mut child = Command::new(backend.join(".venv/Scripts/python.exe"))
            .args(["-I", "-B"])
            .arg(backend.join("tests/frozen_rollback.py"))
            .current_dir(&root)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        serde_json::to_writer(child.stdin.take().unwrap(), &input).unwrap();
        let result = child.wait_with_output().unwrap();
        assert!(result.status.success(), "候选回退测试失败 {stage}");
        let output: Value = serde_json::from_slice(&result.stdout).unwrap();
        slots = output["slots"].clone();
        assert_eq!(slots, json!([]));
        println!("T018 {stage} 通过");
        Ok(output["snapshot"].clone())
    };

    let mut old = open()?;
    let mut settings = old.settings()?;
    settings.consent = Some(Uuid::new_v4().to_string());
    old.configure(&settings, true)?.unwrap();
    let mut voice = old.add("I go.".into(), Some(&wav(16000)), settings.consent.clone())?;
    voice.report = Some(json!({"partial":true,"grammar":{"score":0}}));
    old.update(&voice)?;
    let mut reply = old.reply(&mut voice, "Great!".into(), Uuid::new_v4().to_string())?;
    old.write_audio(&mut reply, &wav(24000))?;
    old.update(&reply)?;
    settings = old.settings()?;
    settings.topic += 1;
    old.configure(&settings, false)?;
    let deleted = old.add("Remove me.".into(), Some(&wav(16000)), None)?;
    let upgraded = handoff("upgrade", old)?;

    let mut old = open()?;
    assert_eq!(old.snapshot()?, upgraded);
    let settings = old.settings()?;
    assert!(settings.consent.is_none() && settings.english && settings.greeted);
    assert_eq!(settings.level, "C1");
    assert!(old.configure(&settings, true)?.is_none());
    assert!(old.get(&deleted.id)?.is_none());
    assert_eq!(old.audio(&old.require(&voice.id)?)?, wav(16000));
    assert_eq!(old.audio(&old.require(&reply.id)?)?, wav(24000));
    assert_eq!(upgraded["messages"][3]["text"], "新版留言");
    // 仅删除提问，保留单侧回复及回听。再次升级时核对新消息和撤权状态。
    old.remove(Some(&voice.id))?;
    old.add("回退后新增".into(), None, None)?;
    let cleared = handoff("clear", old)?;

    let mut old = open()?;
    assert_eq!(old.snapshot()?, cleared);
    assert_eq!(cleared["messages"], json!([]));
    assert_eq!(cleared["settings"], upgraded["settings"]);
    assert!(old.configure(&old.settings()?, true)?.is_none());
    assert_eq!(fs::read_dir(root.join("audio")).unwrap().count(), 0);
    old.add("保留原件".into(), Some(&wav(16000)), None)?;
    handoff("incompatible", old)?;
    Ok(())
}
