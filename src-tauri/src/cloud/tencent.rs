use super::{client, credential, request, INVALID_SOE, STORAGE_ERROR};
use base64::{engine::general_purpose::STANDARD, Engine};
use chrono::{DateTime, Utc};
use hmac::{Hmac, Mac};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::fmt::Write;
use std::time::SystemTime;
use uuid::Uuid;

const HOST: &str = "soe.tencentcloudapi.com";
const CONTENT_TYPE: &str = "application/json; charset=utf-8";
const CHUNK_BYTES: usize = 512 * 1024;
const INVALID_RESULT: &str = "腾讯云发音评测未返回有效结果，请重试。";

fn hmac(key: &[u8], data: &str) -> [u8; 32] {
    let mut mac = Hmac::<Sha256>::new_from_slice(key).expect("HMAC-SHA256 accepts any key length");
    mac.update(data.as_bytes());
    mac.finalize().into_bytes().into()
}

fn authorization(id: &str, key: &str, body: &str, now: DateTime<Utc>) -> String {
    let date = now.format("%Y-%m-%d").to_string();
    let scope = format!("{date}/soe/tc3_request");
    let payload = Sha256::digest(body.as_bytes());
    let canonical = format!(
        "POST\n/\n\ncontent-type:{CONTENT_TYPE}\nhost:{HOST}\n\ncontent-type;host\n{payload:x}"
    );
    let signed = format!(
        "TC3-HMAC-SHA256\n{}\n{scope}\n{:x}",
        now.timestamp(),
        Sha256::digest(canonical.as_bytes())
    );
    let day_key = hmac(format!("TC3{key}").as_bytes(), &date);
    let service_key = hmac(&day_key, "soe");
    let signing_key = hmac(&service_key, "tc3_request");
    let mut signature = String::with_capacity(64);
    for byte in hmac(&signing_key, &signed) {
        write!(signature, "{byte:02x}").expect("writing to a String is infallible");
    }
    format!("TC3-HMAC-SHA256 Credential={id}/{scope}, SignedHeaders=content-type;host, Signature={signature}")
}

// 仅接受录音器生成的标准 16 kHz、16 位、单声道 PCM WAV。分片时只发送完整采样。
fn pcm(wav: &[u8]) -> Result<&[u8], String> {
    if !(46..=44 + 60 * 32_000).contains(&wav.len())
        || !wav.len().is_multiple_of(2)
        || &wav[..4] != b"RIFF"
        || &wav[8..16] != b"WAVEfmt "
        || wav[16..24] != [16, 0, 0, 0, 1, 0, 1, 0]
        || wav[24..28] != 16_000_u32.to_le_bytes()
        || wav[32..36] != [2, 0, 16, 0]
        || &wav[36..40] != b"data"
        || wav[40..44] != ((wav.len() - 44) as u32).to_le_bytes()
    {
        return Err("录音格式异常，请重新录制英语语音。".into());
    }
    Ok(&wav[44..])
}

fn packet(session: &str, seq: usize, last: bool, audio: &[u8]) -> Value {
    json!({
        "SessionId":session, "SeqId":seq, "IsEnd":u8::from(last),
        "WorkMode":0, "EvalMode":3, "ServerType":0, "ScoreCoeff":4.0, "RefText":"",
        "VoiceFileType":1, "VoiceEncodeType":1, "UserVoiceData":STANDARD.encode(audio),
        "IsAsync":0
    })
}

pub async fn soe(wav: &[u8], authorized: impl Fn() -> Result<(), String>) -> Result<Value, String> {
    let audio = pcm(wav)?;
    authorized()?;
    let (id, key): (String, String) =
        serde_json::from_str(&credential("soe")?).map_err(|_| STORAGE_ERROR)?;
    let client = client()?;
    let session = Uuid::new_v4().to_string();
    let chunks = audio.chunks(CHUNK_BYTES);
    let count = chunks.len();
    for (index, chunk) in chunks.enumerate() {
        let last = index + 1 == count;
        let body = packet(&session, index + 1, last, chunk).to_string();
        let now = DateTime::<Utc>::from(SystemTime::now());
        let mut auth =
            reqwest::header::HeaderValue::from_str(&authorization(&id, &key, &body, now))
                .map_err(|_| INVALID_SOE)?;
        auth.set_sensitive(true);
        let builder = client
            .post(format!("https://{HOST}/"))
            .header("Content-Type", CONTENT_TYPE)
            .header("X-TC-Action", "TransmitOralProcessWithInit")
            .header("X-TC-Version", "2018-07-24")
            .header("X-TC-Timestamp", now.timestamp())
            .header("X-TC-Region", "ap-shanghai")
            .header("Authorization", auth)
            .body(body);
        authorized()?;
        let data = request(builder, "腾讯云 SOE").await?;
        let reply = &data["Response"];
        if let Some(error) = reply.get("Error") {
            return Err(service_error(error["Code"].as_str().unwrap_or_default()).into());
        }
        if reply["SessionId"] != session || reply["Status"] == "Failed" {
            return Err(INVALID_RESULT.into());
        }
        if last {
            return scores(reply);
        }
    }
    Err(INVALID_RESULT.into())
}

fn service_error(code: &str) -> &'static str {
    match code {
        "ResourceUnavailable.AuthorizeError" => "请检查腾讯云口语评测是否已开通及账号余额。",
        "InternalError.VoiceMsgTooShort" => "发音评测样本不足，请录制更长的英语语音。",
        "InvalidParameterValue.AudioLimitExceeded"
        | "InvalidParameterValue.VoiceLengthTooLong"
        | "InvalidParameterValue.AudioDataSizeLimitExceeded" => {
            "录音超过腾讯云评测限制，请缩短后重录。"
        }
        _ if code.starts_with("AuthFailure") || code.starts_with("UnauthorizedOperation") => {
            INVALID_SOE
        }
        _ => "腾讯云评测失败，请检查服务状态后重试。",
    }
}

fn scores(reply: &Value) -> Result<Value, String> {
    if reply
        .get("Status")
        .is_some_and(|status| status != "Finished")
    {
        return Err(INVALID_RESULT.into());
    }
    let accuracy = reply["PronAccuracy"]
        .as_f64()
        .filter(|x| (0.0..=100.0).contains(x))
        .map(|x| x.round() as u8);
    let fluency = reply["PronFluency"]
        .as_f64()
        .filter(|x| (0.0..=1.0).contains(x))
        // 直接比较百分位中点，避免 0.145 * 100 落在 14.5 下方。
        .map(|x| {
            (0..100)
                .take_while(|n| x >= (f64::from(*n) + 0.5) / 100.0)
                .count() as u8
        });
    if accuracy.is_none() && fluency.is_none() {
        return Err(INVALID_RESULT.into());
    }
    Ok(json!({"accuracy":accuracy, "fluency":fluency}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn signature_uses_utc_date_and_exact_payload() {
        // 独立用 Node crypto 按腾讯云 TC3 示例计算的固定向量。
        let time = DateTime::from_timestamp(1_704_067_200, 0).unwrap();
        assert_eq!(authorization("example", "test", "{}", time),
            "TC3-HMAC-SHA256 Credential=example/2024-01-01/soe/tc3_request, SignedHeaders=content-type;host, Signature=836d7b29223bef40a6f0c6c23c8171bab5c032e9b0cf4ba3f980f49bec8c91f9");
    }

    #[test]
    fn raw_audio_is_framed_for_english_free_speech() {
        let mut wav =
            b"RIFF\0\0\0\0WAVEfmt \x10\0\0\0\x01\0\x01\0\x80\x3e\0\0\0\x7d\0\0\x02\0\x10\0data"
                .to_vec();
        let len = 60_u32 * 32_000;
        wav[4..8].copy_from_slice(&(len + 36).to_le_bytes());
        wav.extend_from_slice(&len.to_le_bytes());
        wav.resize(44 + len as usize, 13);
        let frames = pcm(&wav).unwrap().chunks(CHUNK_BYTES);
        let count = frames.len();
        assert_eq!(count, 4);
        for (i, audio) in frames.enumerate() {
            let part = packet("exercise", i + 1, i + 1 == count, audio);
            assert_eq!(part["SessionId"], "exercise");
            assert_eq!(part["SeqId"], i + 1);
            assert_eq!(part["IsEnd"], u8::from(i == 3));
            assert_eq!(part["WorkMode"], 0);
            assert_eq!(part["ServerType"], 0);
            assert_eq!(part["EvalMode"], 3);
            assert_eq!(part["RefText"], "");
            assert_eq!(part["VoiceFileType"], 1);
            let data = part["UserVoiceData"].as_str().unwrap();
            assert!(data.len() < 1_000_000);
            assert_eq!(STANDARD.decode(data).unwrap(), audio);
        }
        wav.push(0);
        assert!(pcm(&wav).is_err());
        assert!(pcm(&[]).is_err());
    }

    #[test]
    fn scores_are_independent_and_preserve_zero() {
        for (raw, rounded) in [(0.145, 15), (0.285, 29), (0.565, 57), (1.0, 100)] {
            assert_eq!(
                scores(&json!({"PronFluency":raw})).unwrap()["fluency"],
                rounded
            );
        }
        let reply = json!({
            "Status":"Finished","PronAccuracy":85.6,"PronFluency":0.82,
            "PronCompletion":-1,"SuggestedScore":93
        });
        assert_eq!(scores(&reply).unwrap(), json!({"accuracy":86,"fluency":82}));
        for invalid in [json!(-1), json!(101), json!("35"), Value::Null] {
            let reply = json!({"PronAccuracy":invalid,"PronFluency":0});
            assert_eq!(
                scores(&reply).unwrap(),
                json!({"accuracy":null,"fluency":0})
            );
        }
        for reply in [
            json!({"PronAccuracy":0}),
            json!({"PronAccuracy":0,"PronFluency":1.01}),
        ] {
            assert_eq!(
                scores(&reply).unwrap(),
                json!({"accuracy":0,"fluency":null})
            );
        }
        assert!(scores(&json!({"Status":"Evaluating","PronAccuracy":85})).is_err());
        assert!(scores(&json!({"Status":"Failed","PronAccuracy":99})).is_err());
        assert!(scores(&json!({"PronCompletion":1})).is_err());
    }
}
