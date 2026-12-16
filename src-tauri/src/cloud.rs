//! 云端调用只返回应用需要的结果。凭据、HTTP 错误正文和签名都留在此边界内。
mod deepseek;
mod stream;
pub use stream::ChatEvent;
mod tencent;

pub use deepseek::{analyze, chat, test, translate};
pub use tencent::soe;

use keyring::{Entry, Error};
use reqwest::{Client, RequestBuilder, StatusCode};
use serde_json::Value;
use std::time::Duration;

const STORAGE_ERROR: &str = "无法访问 Windows 凭据管理器，请检查系统凭据服务后重试。";
const INVALID_KEY: &str = "DeepSeek 密钥无效或无权访问，请在设置中更换。";
const INVALID_SOE: &str = "腾讯云鉴权失败，请检查系统时间、SOE 权限及设置中的凭据。";

fn entry(service: &str) -> Result<Entry, String> {
    if !matches!(service, "deepseek" | "soe") {
        return Err("未知服务。".into());
    }
    Entry::new("SpeakingPractice", service).map_err(|_| STORAGE_ERROR.to_owned())
}

fn credential(service: &str) -> Result<String, String> {
    entry(service)?.get_password().map_err(|error| {
        match error {
            Error::NoEntry if service == "soe" => "请先在设置中保存腾讯云凭据。",
            Error::NoEntry => "请先在设置中保存 DeepSeek 密钥。",
            _ => STORAGE_ERROR,
        }
        .to_owned()
    })
}

pub fn configured(service: &str) -> Result<bool, String> {
    match entry(service)?.get_password() {
        Ok(value) => Ok(!value.is_empty()),
        Err(Error::NoEntry) => Ok(false),
        Err(_) => Err(STORAGE_ERROR.into()),
    }
}

pub fn clear(service: &str) -> Result<(), String> {
    match entry(service)?.delete_credential() {
        Ok(()) | Err(Error::NoEntry) => Ok(()),
        Err(_) => Err(STORAGE_ERROR.into()),
    }
}

pub async fn save(service: &str, key: &str, secret_id: &str) -> Result<(), String> {
    let entry = entry(service)?;
    let key = key.trim();
    let secret_id = secret_id.trim();
    if key.is_empty() || !key.bytes().all(|b| b.is_ascii_graphic()) {
        return Err("请输入有效的密钥，检查是否包含空格或换行。".into());
    }
    if service == "deepseek" {
        deepseek::verify(key).await?;
        return entry.set_password(key).map_err(|_| STORAGE_ERROR.into());
    }
    if secret_id.is_empty() || !secret_id.bytes().all(|b| b.is_ascii_alphanumeric()) {
        return Err("请检查腾讯云 SecretId。".into());
    }
    // 成对写入同一个系统凭据，避免更换失败时混用新旧账号。
    let pair = serde_json::to_string(&(secret_id, key)).map_err(|_| STORAGE_ERROR)?;
    entry.set_password(&pair).map_err(|_| STORAGE_ERROR.into())
}

fn client() -> Result<Client, String> {
    Client::builder()
        .https_only(true)
        .redirect(reqwest::redirect::Policy::none())
        .retry(reqwest::retry::never())
        .connect_timeout(Duration::from_secs(8))
        .timeout(Duration::from_secs(40))
        .build()
        .map_err(|_| "无法建立安全连接，请检查网络和系统时间。".into())
}

async fn request(builder: RequestBuilder, service: &str) -> Result<Value, String> {
    send(builder, service)
        .await?
        .json()
        .await
        .map_err(|_| format!("{service} 返回格式异常，请稍后重试。"))
}

async fn send(builder: RequestBuilder, service: &str) -> Result<reqwest::Response, String> {
    let network_error = |err: reqwest::Error| {
        if err.is_timeout() {
            format!("{service} 请求超时，请检查网络后重试。")
        } else if err.is_decode() {
            format!("{service} 返回格式异常，请稍后重试。")
        } else {
            format!("无法连接{service}，请检查网络后重试。")
        }
    };
    let response = builder.send().await.map_err(network_error)?;
    match response.status() {
        StatusCode::OK => Ok(response),
        StatusCode::UNAUTHORIZED | StatusCode::FORBIDDEN => Err(if service == "DeepSeek" {
            INVALID_KEY
        } else {
            INVALID_SOE
        }
        .into()),
        StatusCode::PAYMENT_REQUIRED => Err(format!("{service} 余额不足，请检查账号余额。")),
        StatusCode::TOO_MANY_REQUESTS => Err(format!("{service} 请求频繁，请稍后重试。")),
        _ => Err(format!("{service} 请求失败，请检查服务状态后重试。")),
    }
}

#[cfg(all(test, windows))]
mod tests {
    use super::*;

    #[test]
    fn windows_credential_round_trip_uses_an_isolated_target() {
        let target = format!("SpeakingPractice.Test.{}", uuid::Uuid::new_v4());
        let stored = Entry::new(&target, "soe").unwrap();
        let reopened = Entry::new(&target, "soe").unwrap();
        assert!(matches!(stored.get_password(), Err(Error::NoEntry)));
        stored.set_password("first-test-value").unwrap();
        let first = reopened.get_password();
        let updated = reopened.set_password("second-test-value");
        let second = stored.get_password();
        stored.delete_credential().unwrap();
        assert_eq!(first.unwrap(), "first-test-value");
        updated.unwrap();
        assert_eq!(second.unwrap(), "second-test-value");
        assert!(matches!(reopened.get_password(), Err(Error::NoEntry)));
    }
}
