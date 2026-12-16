use std::{
    io::{self, Read, Write},
    path::{Path, PathBuf},
    process::{Child, ChildStdin, ChildStdout, Command, Stdio},
    sync::{mpsc, Mutex},
    thread,
    time::Duration,
};

pub struct Speech {
    root: PathBuf,
    vad: Mutex<Option<Worker>>,
    asr: Mutex<Option<Worker>>,
    tts: Mutex<Option<Worker>>,
}

impl Speech {
    pub fn new(root: PathBuf) -> Self {
        Self {
            root,
            vad: Mutex::default(),
            asr: Mutex::default(),
            tts: Mutex::default(),
        }
    }

    pub fn detect(&self, wav: &[u8]) -> Result<bool, String> {
        match self.request(&self.vad, "vad", wav, |_| {})?.as_slice() {
            [0] => Ok(false),
            [1] => Ok(true),
            _ => Err("人声检测异常，请重新录音。".into()),
        }
    }

    pub fn transcribe(&self, wav: &[u8]) -> Result<String, String> {
        self.transcribe_progress(wav, |_| {})
    }

    pub fn transcribe_progress(
        &self,
        wav: &[u8],
        progress: impl FnMut(String) + Send,
    ) -> Result<String, String> {
        let bytes = self.request(&self.asr, "asr", wav, progress)?;
        String::from_utf8(bytes)
            .ok()
            .filter(|text| text.chars().any(|c| c.is_ascii_alphanumeric()))
            .ok_or_else(|| "未识别到英语，请重试或靠近麦克风重新录音。".into())
    }

    pub fn synthesize(&self, text: &str) -> Result<Vec<u8>, String> {
        if text.trim().is_empty() {
            return Err("没有可朗读的内容。".into());
        }
        let wav = self.request(&self.tts, "tts", text.as_bytes(), |_| {})?;
        if wav.len() <= 44 || !wav.starts_with(b"RIFF") {
            return Err("语音合成异常，请重试。".into());
        }
        Ok(wav)
    }

    fn request(
        &self,
        slot: &Mutex<Option<Worker>>,
        mode: &str,
        input: &[u8],
        progress: impl FnMut(String) + Send,
    ) -> Result<Vec<u8>, String> {
        let error = "本地语音组件不可用，请重试。若仍失败，请重新安装完整应用。";
        let mut guard = slot.lock().map_err(|_| error)?;
        if guard.is_none() {
            *guard = Some(Worker::spawn(&self.root, mode).map_err(|_| error)?);
        }
        let worker = guard.as_mut().ok_or(error)?;
        let result = worker.infer(input, progress);
        if result.is_err() {
            *guard = None;
        }
        result.map_err(|_| error.into())
    }
}

struct Worker {
    child: Child,
    stdin: ChildStdin,
    stdout: ChildStdout,
}

impl Worker {
    fn spawn(root: &Path, mode: &str) -> io::Result<Self> {
        let mut command = Command::new(root.join("node.exe"));
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            command.creation_flags(0x08000000); // CREATE_NO_WINDOW
        }
        let mut child = command
            .current_dir(root)
            .args(["speech-worker.cjs", mode])
            .env_remove("NODE_OPTIONS")
            .env_remove("NODE_PATH")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()?;
        Ok(Self {
            stdin: child.stdin.take().expect("piped stdin"),
            stdout: child.stdout.take().expect("piped stdout"),
            child,
        })
    }

    fn infer(&mut self, input: &[u8], progress: impl FnMut(String) + Send) -> io::Result<Vec<u8>> {
        // 同时约束管道读写与模型执行。进程卡住时关闭管道，释放队首。
        thread::scope(|scope| {
            let (send, recv) = mpsc::channel();
            let stdin = &mut self.stdin;
            let stdout = &mut self.stdout;
            scope.spawn(move || {
                let _ = send.send(exchange(stdin, stdout, input, progress));
            });
            match recv.recv_timeout(Duration::from_secs(90)) {
                Ok(result) => result,
                Err(_) => {
                    let _ = self.child.kill();
                    Err(io::ErrorKind::TimedOut.into())
                }
            }
        })
    }
}

impl Drop for Worker {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn exchange(
    mut stdin: impl Write,
    mut stdout: impl Read,
    input: &[u8],
    mut progress: impl FnMut(String),
) -> io::Result<Vec<u8>> {
    stdin.write_all(&(input.len() as u32).to_le_bytes())?;
    stdin.write_all(input)?;
    loop {
        let mut header = [0; 4];
        stdout.read_exact(&mut header)?;
        let frame = u32::from_le_bytes(header);
        let length = (frame & 0x7fff_ffff) as usize;
        if length > 32 * 1024 * 1024 {
            return Err(io::ErrorKind::InvalidData.into());
        }
        let mut output = vec![0; length];
        stdout.read_exact(&mut output)?;
        if frame >> 31 == 0 {
            return Ok(output);
        }
        progress(String::from_utf8(output).map_err(|_| io::ErrorKind::InvalidData)?);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Instant;

    #[test]
    fn rejects_corrupt_worker_output() {
        assert!(exchange(Vec::new(), &u32::MAX.to_le_bytes()[..], b"test", |_| {}).is_err());
        assert!(exchange(Vec::new(), &8u32.to_le_bytes()[..], b"test", |_| {}).is_err());
    }

    #[test]
    fn only_final_frame_completes_request() {
        let bytes = b"\x02\0\0\x80Hi\x03\0\0\0Hi!";
        let mut partial = Vec::new();
        let result = exchange(Vec::new(), &bytes[..], b"wav", |s| partial.push(s)).unwrap();
        assert_eq!(partial, ["Hi"]);
        assert_eq!(result, b"Hi!");
        assert!(exchange(Vec::new(), &bytes[..6], b"wav", |_| {}).is_err());
    }

    #[test]
    #[ignore = "需要先执行 scripts/prepare-speech.ps1"]
    fn offline_round_trip() {
        let speech = Speech::new(Path::new(env!("CARGO_MANIFEST_DIR")).join("speech"));
        for text in ["Yesterday I go shopping.", "Pretty good!"] {
            let start = Instant::now();
            let audio = speech.synthesize(text).unwrap();
            println!("合成 {text} {:?}", start.elapsed());
            assert_eq!(
                u32::from_le_bytes(audio[24..28].try_into().unwrap()),
                24_000
            );
            let mut wav = audio[..44].to_vec();
            // 将 Kokoro 的 24 kHz 单声道样本转换为 16 kHz，并填充到 10 秒。
            for samples in audio[44..].as_chunks::<6>().0 {
                wav.extend_from_slice(&samples[..2]);
                wav.extend_from_slice(&samples[4..]);
            }
            wav.resize(320044, 0);
            wav[4..8].copy_from_slice(&320036u32.to_le_bytes());
            wav[24..28].copy_from_slice(&16000u32.to_le_bytes());
            wav[28..32].copy_from_slice(&32000u32.to_le_bytes());
            wav[40..44].copy_from_slice(&320000u32.to_le_bytes());
            let start = Instant::now();
            assert!(speech.detect(&wav).unwrap());
            println!("人声检测 {:?}", start.elapsed());
            let transcript = speech.transcribe(&wav).unwrap();
            println!("检测与转写 {:?} {transcript}", start.elapsed());
            assert!(transcript
                .to_lowercase()
                .contains(text.trim_end_matches(['.', '!']).to_lowercase().as_str()));
            if text.starts_with("Yesterday") {
                let samples = wav[44..].to_vec();
                wav.extend_from_slice(&samples);
                wav[4..8].copy_from_slice(&640036u32.to_le_bytes());
                wav[40..44].copy_from_slice(&640000u32.to_le_bytes());
                let start = Instant::now();
                let mut partial = Vec::new();
                assert!(speech.detect(&wav).unwrap());
                let result = speech
                    .transcribe_progress(&wav, |s| {
                        println!("中间结果 {:?} {s}", start.elapsed());
                        partial.push(s);
                    })
                    .unwrap();
                println!("最终结果 {:?} {result}", start.elapsed());
                // 同轮进度必须逐字保留。独立推理只容许大小写不同。
                assert_eq!(partial.len(), 1);
                assert!(result.starts_with(&format!("{} ", partial[0])));
                assert!(result.eq_ignore_ascii_case(&format!("{transcript} {transcript}")));
            }
            wav[44..].fill(0);
            assert!(!speech.detect(&wav).unwrap());
        }
    }
}
