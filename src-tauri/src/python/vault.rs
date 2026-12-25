//! 两个固定槽位。服务名只由宿主决定，不从请求或网页读取。
use keyring::{mock::MockCredential, Entry, Error};
use serde_json::{json, Value};
use std::sync::{Arc, Mutex};

// 按窗口隔离。一次恢复前后的两个凭据线程共享同一把锁。
#[derive(Clone)]
pub(super) struct SharedVault(pub(super) Arc<Mutex<Vault>>);

impl Default for SharedVault {
    fn default() -> Self {
        Self(Arc::new(Mutex::new(Vault::sandbox())))
    }
}

enum Slot {
    DeepSeek,
    Soe,
}

enum Action {
    Configured,
    Read,
    Write(String),
    Clear,
}

pub(super) struct Request(Slot, Action);

impl Request {
    pub(super) fn parse(op: &str, data: Value) -> Option<Self> {
        let Value::Object(mut fields) = data else {
            return None;
        };
        let slot = match fields.remove("slot")?.as_str()? {
            "deepseek" => Slot::DeepSeek,
            "soe" => Slot::Soe,
            _ => return None,
        };
        let action = match op {
            "configured" => Action::Configured,
            "read" => Action::Read,
            "write" => {
                let Value::String(value) = fields.remove("value")? else {
                    return None;
                };
                // CredentialBlobSize 上限为 2560 字节，keyring 使用 UTF-16。
                if value.is_empty() || value.contains('\0') || value.encode_utf16().count() > 1280 {
                    return None;
                }
                Action::Write(value)
            }
            "clear" => Action::Clear,
            _ => return None,
        };
        fields.is_empty().then_some(Self(slot, action))
    }
}

pub(super) struct Vault {
    deepseek: Entry,
    soe: Entry,
}

impl Vault {
    #[cfg(any(test, feature = "python-candidate"))]
    pub(super) fn windows(service: &str) -> keyring::Result<Self> {
        Ok(Self {
            deepseek: Entry::new(service, "deepseek")?,
            soe: Entry::new(service, "soe")?,
        })
    }

    pub(super) fn sandbox() -> Self {
        // 使用 keyring 的单条内存凭据，避免修改进程级凭据后端或写入个人账户。
        fn simulated(value: &str) -> Entry {
            let entry = Entry::new_with_credential(Box::<MockCredential>::default());
            entry.set_password(value).expect("初始化内存凭据失败");
            entry
        }
        Self {
            deepseek: simulated("mock-key"),
            soe: simulated(r#"["mockId","mock-key"]"#),
        }
    }

    pub(super) fn execute(&self, request: Request) -> Value {
        match self.apply(request) {
            Ok(value) => json!({"value":value}),
            Err(_) => json!({"error":"vault"}),
        }
    }

    fn apply(&self, Request(slot, action): Request) -> keyring::Result<Value> {
        let entry = match slot {
            Slot::DeepSeek => &self.deepseek,
            Slot::Soe => &self.soe,
        };
        match action {
            Action::Read | Action::Configured => {
                let value = match entry.get_password() {
                    Ok(value) => Some(value),
                    Err(Error::NoEntry) => None,
                    Err(error) => return Err(error),
                };
                if matches!(action, Action::Configured) {
                    return Ok(json!(value.is_some_and(|s| !s.is_empty())));
                }
                return Ok(json!(value));
            }
            Action::Clear => match entry.delete_credential() {
                Ok(()) | Err(Error::NoEntry) => {}
                Err(error) => return Err(error),
            },
            Action::Write(value) => entry.set_password(&value)?,
        }
        Ok(Value::Null)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn run(vault: &Vault, op: &str, slot: &str, value: Option<&str>) -> Value {
        let mut data = json!({"slot":slot});
        if let Some(value) = value {
            data["value"] = json!(value);
        }
        vault.execute(Request::parse(op, data).unwrap())
    }

    #[test]
    fn rejects_other_accounts_and_bad_payloads() {
        for (op, data) in [
            ("read", json!({"slot":"other"})),
            ("write", json!({"slot":"deepseek","value":17})),
            ("write", json!({"slot":"deepseek","value":""})),
            ("write", json!({"slot":"deepseek","value":"a".repeat(1281)})),
            ("clear", json!({"slot":"soe","service":"external"})),
            ("configured", json!({"slot":"soe","value":"surplus"})),
            ("enumerate", json!({"slot":"soe"})),
        ] {
            assert!(Request::parse(op, data).is_none());
        }
    }

    #[test]
    fn inaccessible_entry_and_failed_replacement_do_not_disclose_or_erase() {
        let vault = Vault::sandbox();
        let mock = vault
            .deepseek
            .get_credential()
            .downcast_ref::<MockCredential>()
            .unwrap();
        for op in ["configured", "read", "write", "clear"] {
            mock.set_error(Error::Invalid("hidden".into(), "private".into()));
            let value = (op == "write").then_some("replacement");
            assert_eq!(run(&vault, op, "deepseek", value), json!({"error":"vault"}));
            assert_eq!(
                run(&vault, "read", "deepseek", None),
                json!({"value":"mock-key"})
            );
        }
    }

    #[cfg(windows)]
    #[test]
    fn windows_round_trip_in_random_service_matches_old_keyring_layout() {
        // 和 cloud.rs 使用相同的 Entry 构造方式及 SOE 的二元组格式。
        let service = format!("SpeakingPractice.Test.{}", uuid::Uuid::new_v4());
        let open = || Vault::windows(&service).unwrap();
        struct Cleanup(Entry);
        impl Drop for Cleanup {
            fn drop(&mut self) {
                let _ = self.0.delete_credential();
            }
        }
        let pair = serde_json::to_string(&("sampleId", "fake-old")).unwrap();
        for (slot, first, second) in [
            ("deepseek", "fake-old", "fake-new"),
            ("soe", pair.as_str(), r#"["newId","fake-new"]"#),
        ] {
            let original = Entry::new(&service, slot).unwrap();
            assert!(matches!(original.get_password(), Err(Error::NoEntry)));
            let original = Cleanup(original);
            assert_eq!(run(&open(), "read", slot, None), json!({"value":null}));
            original.0.set_password(first).unwrap();
            assert_eq!(
                run(&open(), "configured", slot, None),
                json!({"value":true})
            );
            assert_eq!(run(&open(), "read", slot, None), json!({"value":first}));
            assert_eq!(
                run(&open(), "write", slot, Some(second)),
                json!({"value":null})
            );
            assert_eq!(original.0.get_password().unwrap(), second);
            for _ in 0..2 {
                assert_eq!(run(&open(), "clear", slot, None), json!({"value":null}));
            }
            assert!(matches!(original.0.get_password(), Err(Error::NoEntry)));
            assert_eq!(
                run(&open(), "write", slot, Some(first)),
                json!({"value":null})
            );
            original.0.delete_credential().unwrap();
            assert_eq!(
                run(&open(), "configured", slot, None),
                json!({"value":false})
            );
        }
    }
}
