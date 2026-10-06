//! Secrets live only in the OS credential store (Windows Credential Manager, macOS Keychain,
//! Secret Service). The list of keys is closed: anything else is rejected. Values never leave
//! Rust: the frontend only learns whether a key is present.

use std::collections::HashMap;
use std::sync::Mutex;

use serde::{Deserialize, Serialize};

pub const SERVICE: &str = "com.silent4business.madi";

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
// The names mirror the stored key names (`anthropic_api_key`…).
#[allow(clippy::enum_variant_names)]
pub enum SecretKey {
    AnthropicApiKey,
    OpenaiApiKey,
    GeminiApiKey,
    NvidiaApiKey,
    /// Optional separate NVIDIA key for image and video endpoints; falls back to the main one.
    NvidiaMediaApiKey,
    /// Employee token for the organization's MAD server.
    MadServerToken,
}

impl SecretKey {
    pub const ALL: [SecretKey; 6] = [
        SecretKey::AnthropicApiKey,
        SecretKey::OpenaiApiKey,
        SecretKey::GeminiApiKey,
        SecretKey::NvidiaApiKey,
        SecretKey::NvidiaMediaApiKey,
        SecretKey::MadServerToken,
    ];

    pub fn as_str(self) -> &'static str {
        match self {
            SecretKey::AnthropicApiKey => "anthropic_api_key",
            SecretKey::OpenaiApiKey => "openai_api_key",
            SecretKey::GeminiApiKey => "gemini_api_key",
            SecretKey::NvidiaApiKey => "nvidia_api_key",
            SecretKey::NvidiaMediaApiKey => "nvidia_media_api_key",
            SecretKey::MadServerToken => "mad_server_token",
        }
    }

    pub fn parse(s: &str) -> Option<Self> {
        Self::ALL.into_iter().find(|k| k.as_str() == s)
    }
}

#[derive(Debug, thiserror::Error, Clone, PartialEq, Eq)]
pub enum SecretError {
    #[error("unknown secret key")]
    UnknownKey,
    #[error("the value does not look like an API key")]
    InvalidValue,
    #[error("the system credential store is not available")]
    StoreUnavailable,
    #[error("the system credential store rejected the operation")]
    StoreFailed,
}

/// Storage backend. The OS store in the app, an in-memory map in tests.
pub trait SecretStore: Send + Sync {
    fn get(&self, key: SecretKey) -> Result<Option<String>, SecretError>;
    fn set(&self, key: SecretKey, value: &str) -> Result<(), SecretError>;
    fn delete(&self, key: SecretKey) -> Result<(), SecretError>;
}

pub struct OsStore;

impl OsStore {
    fn entry(key: SecretKey) -> Result<keyring::Entry, SecretError> {
        keyring::Entry::new(SERVICE, key.as_str()).map_err(|_| SecretError::StoreUnavailable)
    }
}

impl SecretStore for OsStore {
    fn get(&self, key: SecretKey) -> Result<Option<String>, SecretError> {
        match Self::entry(key)?.get_password() {
            Ok(v) => Ok(Some(v)),
            Err(keyring::Error::NoEntry) => Ok(None),
            Err(_) => Err(SecretError::StoreFailed),
        }
    }

    fn set(&self, key: SecretKey, value: &str) -> Result<(), SecretError> {
        Self::entry(key)?
            .set_password(value)
            .map_err(|_| SecretError::StoreFailed)
    }

    fn delete(&self, key: SecretKey) -> Result<(), SecretError> {
        match Self::entry(key)?.delete_credential() {
            Ok(()) | Err(keyring::Error::NoEntry) => Ok(()),
            Err(_) => Err(SecretError::StoreFailed),
        }
    }
}

#[derive(Default)]
pub struct MemoryStore(Mutex<HashMap<SecretKey, String>>);

impl SecretStore for MemoryStore {
    fn get(&self, key: SecretKey) -> Result<Option<String>, SecretError> {
        Ok(lock(&self.0).get(&key).cloned())
    }
    fn set(&self, key: SecretKey, value: &str) -> Result<(), SecretError> {
        lock(&self.0).insert(key, value.to_string());
        Ok(())
    }
    fn delete(&self, key: SecretKey) -> Result<(), SecretError> {
        lock(&self.0).remove(&key);
        Ok(())
    }
}

fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

/// API keys are single-line printable ASCII without spaces.
pub fn validate_api_key(value: &str) -> Result<String, SecretError> {
    let v = value.trim();
    let ok = (8..=4096).contains(&v.len()) && v.chars().all(|c| c.is_ascii_graphic());
    if ok {
        Ok(v.to_string())
    } else {
        Err(SecretError::InvalidValue)
    }
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SecretStatus {
    pub key: SecretKey,
    pub present: bool,
}

/// Cached access to the store. The cache avoids hitting the OS store on every request.
pub struct Secrets {
    store: Box<dyn SecretStore>,
    cache: Mutex<HashMap<SecretKey, Option<String>>>,
}

impl Secrets {
    pub fn new(store: Box<dyn SecretStore>) -> Self {
        Self { store, cache: Mutex::new(HashMap::new()) }
    }

    pub fn os() -> Self {
        Self::new(Box::new(OsStore))
    }

    pub fn memory() -> Self {
        Self::new(Box::new(MemoryStore::default()))
    }

    pub fn get(&self, key: SecretKey) -> Option<String> {
        if let Some(v) = lock(&self.cache).get(&key) {
            return v.clone();
        }
        match self.store.get(key) {
            Ok(v) => {
                lock(&self.cache).insert(key, v.clone());
                v
            }
            Err(e) => {
                log::warn!("secret read failed: key={} error={e}", key.as_str());
                None
            }
        }
    }

    /// First present key in the list.
    pub fn get_any(&self, keys: &[SecretKey]) -> Option<String> {
        keys.iter().find_map(|k| self.get(*k))
    }

    pub fn has(&self, key: SecretKey) -> bool {
        self.get(key).is_some()
    }

    pub fn set(&self, key: SecretKey, value: &str) -> Result<(), SecretError> {
        let value = validate_api_key(value)?;
        self.store.set(key, &value)?;
        lock(&self.cache).insert(key, Some(value));
        Ok(())
    }

    pub fn delete(&self, key: SecretKey) -> Result<(), SecretError> {
        self.store.delete(key)?;
        lock(&self.cache).insert(key, None);
        Ok(())
    }

    pub fn status(&self) -> Vec<SecretStatus> {
        SecretKey::ALL
            .into_iter()
            .map(|key| SecretStatus { key, present: self.has(key) })
            .collect()
    }
}

/// Replaces anything that looks like a provider key in text coming back from a provider
/// (error bodies sometimes echo a masked key).
pub fn redact(text: &str) -> String {
    const PREFIXES: [&str; 6] = ["sk-", "nvapi-", "AIza", "sk-ant-", "ghp_", "mad_"];
    text.split_inclusive(char::is_whitespace)
        .map(|word| {
            let trimmed = word.trim_matches(|c: char| !c.is_ascii_alphanumeric() && c != '-' && c != '_');
            if trimmed.len() >= 12 && PREFIXES.iter().any(|p| trimmed.starts_with(p)) {
                word.replace(trimmed, "[redacted]")
            } else {
                word.to_string()
            }
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn closed_list_round_trips() {
        for key in SecretKey::ALL {
            assert_eq!(SecretKey::parse(key.as_str()), Some(key));
        }
        assert_eq!(SecretKey::parse("github_token"), None);
    }

    #[test]
    fn validates_api_keys() {
        assert!(validate_api_key("  nvapi-abcdefghijkl  ").is_ok());
        assert_eq!(validate_api_key("short"), Err(SecretError::InvalidValue));
        assert_eq!(validate_api_key("has space inside"), Err(SecretError::InvalidValue));
        assert_eq!(validate_api_key("línea-con-ñ-12345"), Err(SecretError::InvalidValue));
    }

    #[test]
    fn cache_and_fallback() {
        let s = Secrets::memory();
        assert!(!s.has(SecretKey::NvidiaApiKey));
        s.set(SecretKey::NvidiaApiKey, "nvapi-1234567890").unwrap();
        assert_eq!(
            s.get_any(&[SecretKey::NvidiaMediaApiKey, SecretKey::NvidiaApiKey]).as_deref(),
            Some("nvapi-1234567890")
        );
        s.delete(SecretKey::NvidiaApiKey).unwrap();
        assert!(!s.has(SecretKey::NvidiaApiKey));
        let present: Vec<_> = s.status().into_iter().filter(|st| st.present).collect();
        assert!(present.is_empty());
    }

    #[test]
    fn redacts_key_like_words() {
        let out = redact("Incorrect API key provided: sk-abcdefghijklmnop. Try again");
        assert!(!out.contains("sk-abcdefghijklmnop"));
        assert!(out.contains("[redacted]"));
        assert_eq!(redact("nothing to hide here"), "nothing to hide here");
    }
}
