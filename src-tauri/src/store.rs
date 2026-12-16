use rusqlite::{params, Connection, OptionalExtension};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{collections::HashMap, fs, path::PathBuf};
use tokio::sync::oneshot;
use uuid::Uuid;

pub type Outcome<T> = Result<T, String>;
pub const GONE: &str = "任务已取消";
const STORAGE: &str = "无法读写本地记录，请检查磁盘空间和目录权限。";

fn local<T, E>(result: Result<T, E>) -> Outcome<T> {
    result.map_err(|_| STORAGE.into())
}

#[derive(Serialize, Deserialize, Clone)]
#[serde(rename_all = "camelCase")]
pub struct Settings {
    pub topic: i64,
    pub level: String,
    pub english: bool,
    pub greeted: bool,
    pub consent: Option<String>,
}

#[derive(Serialize, Deserialize, Clone)]
#[serde(rename_all = "camelCase")]
pub struct Message {
    pub id: String,
    pub topic: i64,
    pub parent: Option<String>,
    pub role: String,
    pub text: String,
    pub voice: bool,
    pub audio: bool,
    pub seconds: f64,
    pub detected: bool,
    pub consent: Option<String>,
    pub translation: Option<String>,
    pub report: Option<Value>,
    pub scores: Option<Value>,
    pub errors: HashMap<String, String>,
    pub replied: bool,
}
impl Message {
    pub fn new(topic: i64, role: &str, text: String) -> Self {
        Self {
            id: Uuid::new_v4().to_string(),
            topic,
            parent: None,
            role: role.into(),
            text,
            voice: false,
            audio: false,
            seconds: 0.,
            detected: false,
            consent: None,
            translation: None,
            report: None,
            scores: None,
            errors: HashMap::new(),
            replied: false,
        }
    }
}

pub struct Job {
    pub version: Uuid,
    pub _cancel: oneshot::Sender<()>,
}
// 当前识别轮次只驻留内存，不进入快照和历史记录。
struct Preview {
    id: String,
    ready: Option<(Vec<u8>, String)>,
}

pub struct Narration {
    pub parent: String,
    pub sentences: Vec<String>,
    pub next: usize,
    pub wav: Vec<u8>,
}

impl Narration {
    pub fn append(&mut self, part: &[u8]) -> Outcome<()> {
        if part.len() <= 44
            || !part.starts_with(b"RIFF")
            || &part[8..16] != b"WAVEfmt "
            || &part[36..40] != b"data"
            || (part.len() - 44) as u32 != u32::from_le_bytes(part[40..44].try_into().unwrap())
            || self.wav.len() + part.len() > 128 * 1024 * 1024
        {
            return Err("语音片段异常，请重试合成。".into());
        }
        if self.wav.is_empty() {
            self.wav.extend_from_slice(part);
        } else {
            if self.wav[8..40] != part[8..40] {
                return Err("语音片段格式不一致，请重试合成。".into());
            }
            self.wav.extend_from_slice(&part[44..]);
            let size = self.wav.len() as u32;
            self.wav[4..8].copy_from_slice(&(size - 8).to_le_bytes());
            self.wav[40..44].copy_from_slice(&(size - 44).to_le_bytes());
        }
        self.next += 1;
        Ok(())
    }
}

pub struct Store {
    pub narrations: HashMap<String, Narration>,
    preview: Option<Preview>,
    db: Connection,
    folder: PathBuf,
    pending_cleanup: bool,
    pub jobs: HashMap<(String, String), Job>,
}

impl Store {
    pub fn open(root: PathBuf) -> Outcome<Self> {
        let folder = root.join("audio");
        local(fs::create_dir_all(&folder))?;
        let db = local(Connection::open(root.join("chat.sqlite3")))?;
        local(db.execute_batch(r#"
            PRAGMA secure_delete=ON;
            CREATE TABLE IF NOT EXISTS settings(id INTEGER PRIMARY KEY, data TEXT NOT NULL);
            INSERT OR IGNORE INTO settings VALUES(1,'{"topic":1,"level":"B1","english":false,"greeted":false,"consent":null}');
            CREATE TABLE IF NOT EXISTS messages(seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL, topic INTEGER NOT NULL, data TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS by_topic ON messages(topic,seq);
        "#))?;
        let mut store = Self {
            preview: None,
            db,
            folder,
            pending_cleanup: false,
            jobs: HashMap::new(),
            narrations: HashMap::new(),
        };
        store.cleanup()?;
        Ok(store)
    }

    fn cleanup(&mut self) -> Outcome<()> {
        self.pending_cleanup = false;
        for entry in local(fs::read_dir(&self.folder))? {
            let path = local(entry)?.path();
            let Some(stem) = path.file_stem().and_then(|s| s.to_str()) else {
                continue;
            };
            if Uuid::parse_str(stem).is_err() {
                continue;
            }
            match path.extension().and_then(|s| s.to_str()) {
                Some("wav") if self.get(stem)?.is_some_and(|m| m.audio) => continue,
                Some("tmp" | "wav") => {
                    self.pending_cleanup |= fs::remove_file(path).is_err();
                }
                _ => {}
            }
        }
        Ok(())
    }

    pub fn settings(&self) -> Outcome<Settings> {
        let data: String = local(self.db.query_row(
            "SELECT data FROM settings WHERE id=1",
            [],
            |r| r.get(0),
        ))?;
        local(serde_json::from_str(&data))
    }
    pub fn configure(&mut self, settings: &Settings, greet: bool) -> Outcome<Option<Message>> {
        let changed_topic = settings.topic != self.settings()?.topic;
        let mut updated = settings.clone();
        let tx = local(self.db.transaction())?;
        let mut greeting = None;
        if greet && !updated.greeted {
            updated.greeted = true;
            let msg = Message::new(
                updated.topic,
                "assistant",
                "Hi, I'm Mia! I just got back from a walk. How's your day going?".into(),
            );
            Self::insert(&tx, &msg)?;
            greeting = Some(msg);
        }
        local(tx.execute(
            "UPDATE settings SET data=?1 WHERE id=1",
            [local(serde_json::to_string(&updated))?],
        ))?;
        local(tx.commit())?;
        if changed_topic {
            self.preview = None;
        }
        Ok(greeting)
    }
    pub fn get(&self, id: &str) -> Outcome<Option<Message>> {
        let data: Option<String> = local(
            self.db
                .query_row("SELECT data FROM messages WHERE id=?1", [id], |r| r.get(0))
                .optional(),
        )?;
        data.map(|d| local(serde_json::from_str(&d))).transpose()
    }
    pub fn require(&self, id: &str) -> Outcome<Message> {
        self.get(id)?.ok_or_else(|| GONE.into())
    }

    pub fn snapshot(&mut self) -> Outcome<Value> {
        if self.pending_cleanup {
            self.cleanup()?;
        }
        let mut query = local(self.db.prepare("SELECT data FROM messages ORDER BY seq"))?;
        let mut rows = local(query.query([]))?;
        let mut messages = Vec::new();
        while let Some(row) = local(rows.next())? {
            let data: String = local(row.get(0))?;
            messages.push(local(serde_json::from_str::<Message>(&data))?);
        }
        Ok(
            json!({"settings":self.settings()?,"messages":messages,"pendingCleanup":self.pending_cleanup}),
        )
    }

    pub fn history(&self, id: &str) -> Outcome<Vec<(String, String)>> {
        let mut query = local(self.db.prepare(
            "
          SELECT json_extract(q.data,'$.text'),json_extract(a.data,'$.text')
          FROM messages q JOIN messages a ON json_extract(a.data,'$.parent')=q.id
          JOIN messages current ON current.id=?1
          WHERE q.topic=current.topic AND q.seq<current.seq
          ORDER BY q.seq DESC LIMIT 10",
        ))?;
        let mut pairs = local(
            local(query.query_map([id], |r| Ok((r.get(0)?, r.get(1)?))))?
                .collect::<Result<Vec<_>, _>>(),
        )?;
        pairs.reverse();
        Ok(pairs)
    }

    fn insert(db: &Connection, msg: &Message) -> Outcome<()> {
        local(db.execute(
            "INSERT INTO messages(id,topic,data) VALUES(?1,?2,?3)",
            params![msg.id, msg.topic, local(serde_json::to_string(msg))?],
        ))?;
        Ok(())
    }
    pub fn update(&self, msg: &Message) -> Outcome<()> {
        let changed = local(self.db.execute(
            "UPDATE messages SET data=?1 WHERE id=?2",
            params![local(serde_json::to_string(msg))?, msg.id],
        ))?;
        if changed == 0 {
            return Err(GONE.into());
        }
        Ok(())
    }
    pub fn begin_preview(&mut self) -> String {
        let id = Uuid::new_v4().to_string();
        self.preview = Some(Preview {
            id: id.clone(),
            ready: None,
        });
        id
    }

    pub fn pending_preview(&self, id: &str) -> Outcome<()> {
        match &self.preview {
            Some(p) if p.id == id && p.ready.is_none() => Ok(()),
            _ => Err(GONE.into()),
        }
    }

    pub fn finish_preview(&mut self, id: &str, wav: Vec<u8>, text: String) -> Outcome<()> {
        self.pending_preview(id)?;
        if let Some(p) = &mut self.preview {
            p.ready = Some((wav, text));
        }
        Ok(())
    }

    pub fn discard_preview(&mut self, id: &str) {
        if self.preview.as_ref().is_some_and(|p| p.id == id) {
            self.preview = None;
        }
    }

    pub fn confirm(&mut self, id: &str, consent: Option<String>) -> Outcome<Message> {
        let mut preview = self
            .preview
            .take_if(|p| p.id == id && p.ready.is_some())
            .ok_or(GONE)?;
        let (wav, text) = preview.ready.take().ok_or(GONE)?;
        let saved = self.add(text.clone(), Some(&wav), consent);
        if saved.is_err() {
            preview.ready = Some((wav, text));
            self.preview = Some(preview);
        }
        saved
    }

    pub fn add(
        &mut self,
        text: String,
        audio: Option<&[u8]>,
        consent: Option<String>,
    ) -> Outcome<Message> {
        let settings = self.settings()?;
        let mut msg = Message::new(settings.topic, "user", text);
        if let Some(bytes) = audio {
            if !(46..=1_920_044).contains(&bytes.len()) || msg.text.trim().is_empty() {
                return Err("录音无效，请重新录制。".into());
            }
            msg.seconds = (bytes.len() - 44) as f64 / 32000.;
            msg.voice = true;
            msg.detected = true;
            msg.consent = consent.filter(|v| Some(v) == settings.consent.as_ref());
            if let Err(error) = self.write_audio(&mut msg, bytes) {
                self.cleanup()?;
                return Err(error);
            }
        } else if msg.text.trim().is_empty() || msg.text.len() > 14000 {
            return Err("请输入有效消息，长文本请分段发送。".into());
        }
        if let Err(e) = Self::insert(&self.db, &msg) {
            self.cleanup()?;
            return Err(e);
        }
        Ok(msg)
    }

    pub fn reply(&mut self, msg: &mut Message, text: String, id: String) -> Outcome<Message> {
        let mut answer = Message::new(msg.topic, "assistant", text);
        answer.id = id;
        answer.parent = Some(msg.id.clone());
        msg.replied = true;
        let tx = local(self.db.transaction())?;
        if local(tx.execute(
            "UPDATE messages SET data=?1 WHERE id=?2",
            params![local(serde_json::to_string(msg))?, msg.id],
        ))? == 0
        {
            return Err(GONE.into());
        }
        Self::insert(&tx, &answer)?;
        local(tx.commit())?;
        Ok(answer)
    }

    pub fn write_audio(&self, msg: &mut Message, bytes: &[u8]) -> Outcome<()> {
        let path = self.folder.join(format!("{}.wav", msg.id));
        let temp = path.with_extension("tmp");
        local(fs::write(&temp, bytes))?;
        local(fs::rename(temp, path))?;
        msg.audio = true;
        Ok(())
    }
    pub fn audio(&self, msg: &Message) -> Outcome<Vec<u8>> {
        if !msg.audio {
            return Err("缺少音频。".into());
        }
        fs::read(self.folder.join(format!("{}.wav", msg.id)))
            .map_err(|_| "本地音频无法读取，请检查应用数据目录。".into())
    }
    pub fn remove(&mut self, id: Option<&str>) -> Outcome<()> {
        if id.is_none() {
            self.preview = None;
        }
        local(
            self.db
                .execute("DELETE FROM messages WHERE ?1 IS NULL OR id=?1", [id]),
        )?;
        self.narrations.retain(|reply, n| {
            id.is_some_and(|item| {
                item != reply
                    && (item != n.parent
                        || !self.jobs.contains_key(&(n.parent.clone(), "chat".into())))
            })
        });
        self.jobs
            .retain(|(owner, _), _| id.is_some_and(|item| owner != item));
        self.cleanup()
    }
    pub fn revoke(&mut self) -> Outcome<()> {
        let mut settings = self.settings()?;
        settings.consent = None;
        self.configure(&settings, false)?;
        self.jobs.retain(|(_, stage), _| stage != "soe");
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn preview_is_private_until_confirmed_once() {
        let tmp = tempfile::tempdir().unwrap();
        let mut db = Store::open(tmp.path().to_owned()).unwrap();
        let old = db.begin_preview();
        let id = db.begin_preview();
        assert!(db.finish_preview(&old, vec![1; 50], "old".into()).is_err());
        db.discard_preview(&old);
        let text = "Yesterday I go shopping.";
        db.finish_preview(&id, vec![2; 56], text.into()).unwrap();
        assert!(db.finish_preview(&id, vec![1; 50], "late".into()).is_err());
        assert_eq!(db.snapshot().unwrap()["messages"], json!([]));
        assert_eq!(fs::read_dir(&db.folder).unwrap().count(), 0);
        assert!(db.confirm(&old, None).is_err());
        let msg = db.confirm(&id, None).unwrap();
        assert!(msg.detected && msg.voice && msg.audio);
        assert!(db.confirm(&id, None).is_err());
        drop(db);
        let db = Store::open(tmp.path().to_owned()).unwrap();
        assert_eq!(db.require(&msg.id).unwrap().text, text);
        assert_eq!(db.audio(&msg).unwrap(), vec![2; 56]);
    }

    #[test]
    fn discarded_or_cleared_preview_cannot_be_sent() {
        let tmp = tempfile::tempdir().unwrap();
        let mut db = Store::open(tmp.path().to_owned()).unwrap();
        let id = db.begin_preview();
        db.discard_preview(&id);
        assert!(db.finish_preview(&id, vec![2; 50], "late".into()).is_err());
        let id = db.begin_preview();
        db.finish_preview(&id, vec![2; 50], "ready".into()).unwrap();
        db.remove(None).unwrap();
        assert!(db.confirm(&id, None).is_err());
    }

    #[test]
    fn failed_topic_change_and_failed_save_preserve_preview() {
        let tmp = tempfile::tempdir().unwrap();
        let mut db = Store::open(tmp.path().to_owned()).unwrap();
        let id = db.begin_preview();
        db.finish_preview(&id, vec![3; 50], "My draft".into())
            .unwrap();
        let mut settings = db.settings().unwrap();
        settings.topic += 1;
        db.db.execute_batch("PRAGMA query_only=ON").unwrap();
        assert!(db.configure(&settings, false).is_err());
        assert!(db.confirm(&id, None).is_err());
        assert_eq!(fs::read_dir(&db.folder).unwrap().count(), 0);
        db.db.execute_batch("PRAGMA query_only=OFF").unwrap();
        let msg = db.confirm(&id, None).unwrap();
        assert_eq!(msg.text, "My draft");
        assert_eq!(msg.topic, 1);
        assert_eq!(db.audio(&msg).unwrap(), vec![3; 50]);
    }

    #[test]
    fn combines_only_matching_wave_data() {
        let mut n = Narration {
            parent: "p".into(),
            sentences: vec![],
            next: 0,
            wav: vec![],
        };
        let mut part = vec![0; 48];
        part[..4].copy_from_slice(b"RIFF");
        part[8..16].copy_from_slice(b"WAVEfmt ");
        part[36..40].copy_from_slice(b"data");
        part[40] = 4;
        part[44] = 1;
        n.append(&part).unwrap();
        part[44] = 2;
        n.append(&part).unwrap();
        assert_eq!(n.wav.len(), 52);
        assert_eq!(n.wav[4], 44);
        assert_eq!(n.wav[40], 8);
        assert_eq!(&n.wav[44..], &[1, 0, 0, 0, 2, 0, 0, 0]);
        part[24] = 1;
        assert!(n.append(&part).is_err());
    }
    #[test]
    fn restart_delete_and_reset() {
        let tmp = tempfile::tempdir().unwrap();
        let open = || Store::open(tmp.path().to_owned()).unwrap();
        let mut db = open();
        let settings = db.settings().unwrap();
        db.configure(&settings, true).unwrap().unwrap();
        let mut first = db.add("Miso".into(), Some(&[0; 50]), None).unwrap();
        first.report = Some(json!({"score":92}));
        db.reply(&mut first, "Cat".into(), Uuid::new_v4().to_string())
            .unwrap();
        let second = db.add("Name?".into(), None, None).unwrap();
        drop(db);
        let mut db = open();
        let mut settings = db.settings().unwrap();
        assert!(db.configure(&settings, true).unwrap().is_none());
        assert_eq!(
            db.history(&second.id).unwrap(),
            vec![("Miso".into(), "Cat".into())]
        );
        assert_eq!(db.audio(&first).unwrap().len(), 50);
        settings.topic += 1;
        db.configure(&settings, false).unwrap();
        let third = db.add("New topic".into(), None, None).unwrap();
        assert!(db.history(&third.id).unwrap().is_empty());
        db.remove(Some(&first.id)).unwrap();
        assert!(db.history(&second.id).unwrap().is_empty());
        assert!(db.audio(&first).is_err());
        assert!(db.update(&first).is_err());
        assert!(db
            .reply(&mut first, "late".into(), Uuid::new_v4().to_string())
            .is_err());
        assert_eq!(
            db.snapshot().unwrap()["messages"].as_array().unwrap().len(),
            4
        );
        db.remove(None).unwrap();
        drop(db);
        assert_eq!(open().snapshot().unwrap()["messages"], json!([]));
    }
    #[test]
    fn consent_is_bound_to_send_time() {
        let tmp = tempfile::tempdir().unwrap();
        let mut db = Store::open(tmp.path().to_owned()).unwrap();
        let mut s = db.settings().unwrap();
        s.consent = Some("new".into());
        db.configure(&s, false).unwrap();
        let record =
            |db: &mut Store, consent| db.add("Miso".into(), Some(&[0; 50]), consent).unwrap();
        assert!(record(&mut db, None).consent.is_none());
        assert!(record(&mut db, Some("old".into())).consent.is_none());
        assert_eq!(record(&mut db, s.consent.clone()).consent, s.consent);
        db.revoke().unwrap();
        assert!(record(&mut db, s.consent).consent.is_none());
    }
    #[cfg(windows)]
    #[test]
    fn locked_audio_is_retried_without_blocking_startup() {
        use std::os::windows::fs::OpenOptionsExt;
        let tmp = tempfile::tempdir().unwrap();
        let open = || Store::open(tmp.path().to_owned()).unwrap();
        let mut db = open();
        let msg = db.add("Miso".into(), Some(&[0; 50]), None).unwrap();
        let file = db.folder.join(format!("{}.wav", msg.id));
        let lock = fs::OpenOptions::new()
            .read(true)
            .share_mode(0)
            .open(&file)
            .unwrap();
        db.remove(None).unwrap();
        drop(db);
        let mut db = open();
        assert_eq!(db.snapshot().unwrap()["pendingCleanup"], true);
        drop(lock);
        assert_eq!(db.snapshot().unwrap()["pendingCleanup"], false);
        assert!(!file.exists());
    }
}
