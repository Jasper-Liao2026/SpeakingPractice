use serde_json::Value;

const BROKEN: &str = "Mia 的回复中断，内容未完成。请重试回复。";

#[derive(Debug, PartialEq)]
pub enum ChatEvent {
    Delta(String),
    Sentence(String),
}

#[derive(Default)]
struct Stream {
    line: Vec<u8>,
    data: String,
    answer: String,
    tail: String,
    complete: bool,
}

pub async fn read(
    mut response: reqwest::Response,
    mut emit: impl FnMut(ChatEvent),
) -> Result<String, String> {
    let mut stream = Stream::default();
    while let Some(bytes) = response.chunk().await.map_err(|_| BROKEN)? {
        stream.push(&bytes, &mut emit)?;
        if stream.complete {
            break;
        }
    }
    stream.finish()
}

impl Stream {
    fn push(&mut self, bytes: &[u8], emit: &mut impl FnMut(ChatEvent)) -> Result<(), String> {
        for &byte in bytes {
            if self.complete {
                break;
            }
            if byte != b'\n' {
                if self.line.len() > 65536 {
                    return Err(BROKEN.into());
                }
                self.line.push(byte);
                continue;
            }
            let line = std::str::from_utf8(&self.line)
                .map_err(|_| BROKEN)?
                .trim_end_matches('\r');
            if line.is_empty() && !self.data.is_empty() {
                self.event(emit)?;
            } else if let Some(field) = line.strip_prefix("data:") {
                if self.data.len() > 65536 {
                    return Err(BROKEN.into());
                }
                self.data.push_str(field.trim_start());
                self.data.push('\n');
            }
            self.line.clear();
        }
        Ok(())
    }

    fn event(&mut self, emit: &mut impl FnMut(ChatEvent)) -> Result<(), String> {
        let value: Value = serde_json::from_str(&self.data).map_err(|_| BROKEN)?;
        self.data.clear();
        if value.get("error").is_some() {
            return Err(BROKEN.into());
        }
        if value["choices"].as_array().is_some_and(Vec::is_empty) {
            return Ok(());
        }
        let choice = value["choices"].get(0).ok_or(BROKEN)?;
        match choice["finish_reason"].as_str() {
            Some("stop") => self.complete = true,
            Some(_) => return Err(BROKEN.into()),
            None => {}
        }
        if let Some(delta) = choice["delta"]["content"].as_str() {
            if self.answer.len() + delta.len() > 131072 {
                return Err(BROKEN.into());
            }
            self.answer.push_str(delta);
            self.tail.push_str(delta);
            if !delta.is_empty() {
                emit(ChatEvent::Delta(delta.to_owned()));
            }
        }
        while let Some(end) = boundary(&self.tail) {
            let part = self.tail.drain(..end).collect::<String>();
            if part.chars().any(char::is_alphanumeric) {
                emit(ChatEvent::Sentence(part.trim().to_owned()))
            }
        }
        if self.complete && self.tail.chars().any(char::is_alphanumeric) {
            emit(ChatEvent::Sentence(self.tail.trim().to_owned()));
        }
        Ok(())
    }

    fn finish(self) -> Result<String, String> {
        if !self.complete || !self.answer.chars().any(char::is_alphanumeric) {
            return Err(BROKEN.into());
        }
        Ok(self.answer.trim().to_owned())
    }
}

fn boundary(text: &str) -> Option<usize> {
    for (pos, c) in text.char_indices() {
        if !matches!(c, '.' | '!' | '?' | '。' | '！' | '？' | '\n') {
            continue;
        }
        let rest = &text[pos + c.len_utf8()..];
        if c == '.' {
            let token = text[..pos]
                .split_whitespace()
                .next_back()
                .unwrap_or("")
                .trim_start_matches(['"', '“', '('])
                .to_ascii_lowercase();
            let next = rest.chars().next();
            if matches!(
                token.as_str(),
                "mr" | "mrs"
                    | "ms"
                    | "dr"
                    | "prof"
                    | "st"
                    | "jr"
                    | "sr"
                    | "vs"
                    | "e.g"
                    | "i.e"
                    | "etc"
            ) || token
                .split('.')
                .all(|s| s.len() == 1 && s.as_bytes()[0].is_ascii_alphabetic())
                || (token.ends_with(|c: char| c.is_ascii_digit())
                    && next.is_none_or(|c| c.is_ascii_digit()))
                || next.is_some_and(|c| c.is_ascii_alphabetic() || c == '.')
            {
                continue;
            }
        }
        let suffix = rest.trim_start_matches(['!', '?', '.', '"', '”', '’', ')']);
        return Some(text.len() - suffix.len());
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    fn frame(delta: &str, end: Option<&str>) -> String {
        format!(
            "data: {}\r\n\r\n",
            json!({"choices":[{"delta":{"content":delta},"finish_reason":end}]})
        )
    }
    #[test]
    fn text_arrives_before_the_first_sentence() {
        let mut stream = Stream::default();
        let mut events = Vec::new();
        stream
            .push(frame("I", None).as_bytes(), &mut |e| events.push(e))
            .unwrap();
        assert_eq!(events, [ChatEvent::Delta("I".into())]);
        stream
            .push(frame(" went there.", None).as_bytes(), &mut |e| {
                events.push(e)
            })
            .unwrap();
        assert_eq!(
            events[1..],
            [
                ChatEvent::Delta(" went there.".into()),
                ChatEvent::Sentence("I went there.".into())
            ]
        );
    }
    #[test]
    fn sends_before_stop_across_bytes_and_preserves_tail() {
        let mut stream = Stream::default();
        let mut parts = Vec::new();
        stream
            .push(b": heartbeat\r\n\r\n", &mut |s| {
                if let ChatEvent::Sentence(t) = s {
                    parts.push(t)
                }
            })
            .unwrap();
        for text in [
            "Ask Dr.",
            " Smith about 3.",
            "5 miles. It’s fun!",
            " One more",
        ] {
            for b in frame(text, None).bytes() {
                stream
                    .push(&[b], &mut |s| {
                        if let ChatEvent::Sentence(t) = s {
                            parts.push(t)
                        }
                    })
                    .unwrap();
            }
        }
        assert_eq!(parts, ["Ask Dr. Smith about 3.5 miles.", "It’s fun!"]);
        stream
            .push(frame(" thing", Some("stop")).as_bytes(), &mut |s| {
                if let ChatEvent::Sentence(t) = s {
                    parts.push(t)
                }
            })
            .unwrap();
        assert_eq!(parts[2], "One more thing");
        assert_eq!(stream.finish().unwrap(), parts.join(" "));
    }
    #[test]
    fn incomplete_text_cannot_enter_history() {
        for end in [None, Some("length"), Some("content_filter")] {
            let mut stream = Stream::default();
            let mut parts = vec![];
            stream
                .push(frame("Sounds great.", None).as_bytes(), &mut |s| {
                    if let ChatEvent::Sentence(t) = s {
                        parts.push(t)
                    }
                })
                .unwrap();
            assert_eq!(parts, ["Sounds great."]);
            let _ = stream.push(frame(" unfinished", end).as_bytes(), &mut |s| {
                if let ChatEvent::Sentence(t) = s {
                    parts.push(t)
                }
            });
            assert!(stream.finish().is_err());
            assert_eq!(parts.len(), 1);
        }
        for bad in [
            "data: [DONE]\n\n",
            "data: {bad}\n\n",
            "data: {\"error\":{}}\n\n",
        ] {
            assert!(Stream::default().push(bad.as_bytes(), &mut |_| {}).is_err());
        }
    }
}
