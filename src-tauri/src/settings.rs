//! User settings, persisted as JSON in the data folder with atomic writes. Everything is
//! sanitized on load and save: unknown models fall back to defaults, provider orders are
//! completed, folders must be absolute.

use std::path::{Path, PathBuf};
use std::sync::RwLock;

use serde::{Deserialize, Serialize};

use crate::atomic::{read_json, write_json_atomic};
use crate::catalog::{self, Purpose};
use crate::error::AppResult;
use crate::llm::{ProviderId, Route};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "lowercase")]
pub enum Locale {
    #[default]
    Es,
    En,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "lowercase")]
pub enum Theme {
    #[default]
    System,
    Light,
    Dark,
}

/// Model chosen per provider for one purpose.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ProviderModels {
    pub anthropic: Option<String>,
    pub nvidia: Option<String>,
    pub openai: Option<String>,
    pub gemini: Option<String>,
}

impl ProviderModels {
    fn get(&self, p: ProviderId) -> Option<&String> {
        match p {
            ProviderId::Anthropic => self.anthropic.as_ref(),
            ProviderId::Nvidia => self.nvidia.as_ref(),
            ProviderId::Openai => self.openai.as_ref(),
            ProviderId::Gemini => self.gemini.as_ref(),
        }
    }

    fn set(&mut self, p: ProviderId, v: Option<String>) {
        match p {
            ProviderId::Anthropic => self.anthropic = v,
            ProviderId::Nvidia => self.nvidia = v,
            ProviderId::Openai => self.openai = v,
            ProviderId::Gemini => self.gemini = v,
        }
    }

    fn sanitize(&mut self, purpose: Purpose) {
        for p in ProviderId::ALL {
            let valid = self.get(p).filter(|id| catalog::find(p, id).is_some()).cloned();
            let value = valid.or_else(|| catalog::default_model(p, purpose).map(str::to_string));
            self.set(p, value);
        }
    }
}

/// Provider order and model per provider for one kind of work.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default, rename_all = "camelCase")]
pub struct RouteSettings {
    pub order: Vec<ProviderId>,
    pub models: ProviderModels,
}

impl Default for RouteSettings {
    fn default() -> Self {
        Self { order: ProviderId::ALL.to_vec(), models: ProviderModels::default() }
    }
}

impl RouteSettings {
    fn sanitize(&mut self, purpose: Purpose) {
        let mut order: Vec<ProviderId> = Vec::new();
        for p in self.order.iter().chain(ProviderId::ALL.iter()) {
            if !order.contains(p) {
                order.push(*p);
            }
        }
        self.order = order;
        self.models.sanitize(purpose);
    }

    pub fn route(&self) -> Route {
        Route(
            self.order
                .iter()
                .filter_map(|p| self.models.get(*p).map(|m| (*p, m.clone())))
                .collect(),
        )
    }
}

/// Router: one route per kind of work, editable like the chat order.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(default, rename_all = "camelCase")]
pub struct Router {
    pub chat: RouteSettings,
    pub plan: RouteSettings,
    pub work: RouteSettings,
    pub code: RouteSettings,
}

impl Router {
    pub fn for_purpose(&self, purpose: Purpose) -> &RouteSettings {
        match purpose {
            Purpose::Chat => &self.chat,
            Purpose::Plan => &self.plan,
            Purpose::Work => &self.work,
            Purpose::Code => &self.code,
        }
    }

    fn sanitize(&mut self) {
        self.chat.sanitize(Purpose::Chat);
        self.plan.sanitize(Purpose::Plan);
        self.work.sanitize(Purpose::Work);
        self.code.sanitize(Purpose::Code);
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default, rename_all = "camelCase")]
pub struct Settings {
    pub locale: Locale,
    pub theme: Theme,
    pub router: Router,
    /// Folders the user allowed MADI to read (and MAD to work on).
    pub project_roots: Vec<String>,
    pub mad: crate::mad::MadSettings,
}

impl Default for Settings {
    fn default() -> Self {
        let mut s = Self {
            locale: Locale::default(),
            theme: Theme::default(),
            router: Router::default(),
            project_roots: Vec::new(),
            mad: crate::mad::MadSettings::default(),
        };
        s.sanitize();
        s
    }
}

impl Settings {
    pub fn sanitize(&mut self) {
        self.router.sanitize();
        let mut roots: Vec<String> = Vec::new();
        for r in &self.project_roots {
            let t = r.trim().to_string();
            if Path::new(&t).is_absolute() && !roots.contains(&t) && roots.len() < 32 {
                roots.push(t);
            }
        }
        self.project_roots = roots;
        self.mad.sanitize();
    }

    pub fn roots(&self) -> Vec<PathBuf> {
        self.project_roots.iter().map(PathBuf::from).collect()
    }
}

pub struct SettingsStore {
    path: PathBuf,
    current: RwLock<Settings>,
}

impl SettingsStore {
    pub fn load(data_dir: &Path) -> Self {
        let path = data_dir.join("settings.json");
        let mut settings = match read_json::<Settings>(&path) {
            Ok(Some(s)) => s,
            Ok(None) => Settings::default(),
            Err(e) => {
                log::warn!("settings unreadable, using defaults: {e}");
                Settings::default()
            }
        };
        settings.sanitize();
        Self { path, current: RwLock::new(settings) }
    }

    pub fn get(&self) -> Settings {
        self.current.read().unwrap_or_else(|e| e.into_inner()).clone()
    }

    pub fn save(&self, mut settings: Settings) -> AppResult<Settings> {
        settings.sanitize();
        write_json_atomic(&self.path, &settings)?;
        *self.current.write().unwrap_or_else(|e| e.into_inner()) = settings.clone();
        Ok(settings)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn defaults_have_complete_routes() {
        let s = Settings::default();
        let route = s.router.chat.route();
        assert_eq!(route.0[0], (ProviderId::Anthropic, "claude-opus-5-5".to_string()));
        assert!(route.0.iter().any(|(p, m)| *p == ProviderId::Nvidia && m == "nvidia/nemotron-3-super-120b-a12b"));
        assert_eq!(s.router.plan.route().0[1].1, "nvidia/nemotron-3-ultra-550b-a55b");
    }

    #[test]
    fn sanitizes_unknown_models_orders_and_roots() {
        let mut s = Settings::default();
        s.router.chat.order = vec![ProviderId::Nvidia, ProviderId::Nvidia];
        s.router.chat.models.nvidia = Some("made-up/model".into());
        s.project_roots = vec!["relative/path".into(), "  ".into()];
        s.sanitize();
        assert_eq!(s.router.chat.order.len(), 4);
        assert_eq!(s.router.chat.order[0], ProviderId::Nvidia);
        assert_eq!(s.router.chat.models.nvidia.as_deref(), Some("nvidia/nemotron-3-super-120b-a12b"));
        assert!(s.project_roots.is_empty());
    }

    #[test]
    fn store_round_trip() {
        let dir = tempfile::tempdir().unwrap();
        let store = SettingsStore::load(dir.path());
        let mut s = store.get();
        s.locale = Locale::En;
        store.save(s).unwrap();
        assert_eq!(SettingsStore::load(dir.path()).get().locale, Locale::En);
    }
}
