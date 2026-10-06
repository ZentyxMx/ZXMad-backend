//! General commands: settings, secrets status and the model catalog.

use std::sync::Arc;

use serde::Serialize;
use tauri::State;

use crate::AppState;
use crate::catalog::{self, TextModel};
use crate::error::{AppError, AppResult};
use crate::llm::ProviderId;
use crate::secrets::{SecretKey, SecretStatus};
use crate::settings::Settings;

#[tauri::command]
pub fn settings_get(state: State<'_, Arc<AppState>>) -> Settings {
    state.settings.get()
}

#[tauri::command]
pub fn settings_save(state: State<'_, Arc<AppState>>, settings: Settings) -> AppResult<Settings> {
    let saved = state.settings.save(settings)?;
    log::info!("settings saved");
    // Project folders, semantic search or the MAD server may have changed.
    state.sync_knowledge();
    state.remote.sync();
    Ok(saved)
}

#[tauri::command]
pub fn secrets_status(state: State<'_, Arc<AppState>>) -> Vec<SecretStatus> {
    state.secrets.status()
}

#[tauri::command]
pub fn secret_set(state: State<'_, Arc<AppState>>, key: String, value: String) -> AppResult<()> {
    let key = SecretKey::parse(&key).ok_or(AppError::Secret(crate::secrets::SecretError::UnknownKey))?;
    state.secrets.set(key, &value)?;
    log::info!("secret stored: key={}", key.as_str());
    if key == SecretKey::MadServerToken {
        state.remote.sync();
    }
    Ok(())
}

#[tauri::command]
pub fn secret_delete(state: State<'_, Arc<AppState>>, key: String) -> AppResult<()> {
    let key = SecretKey::parse(&key).ok_or(AppError::Secret(crate::secrets::SecretError::UnknownKey))?;
    state.secrets.delete(key)?;
    log::info!("secret deleted: key={}", key.as_str());
    if key == SecretKey::MadServerToken {
        state.remote.sync();
    }
    Ok(())
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ProviderStatus {
    pub provider: ProviderId,
    pub ready: bool,
}

#[tauri::command]
pub fn providers_status(state: State<'_, Arc<AppState>>) -> Vec<ProviderStatus> {
    ProviderId::ALL
        .into_iter()
        .map(|provider| ProviderStatus { provider, ready: state.llm.available(provider) })
        .collect()
}

#[tauri::command]
pub fn catalog_text_models() -> Vec<TextModel> {
    catalog::TEXT_MODELS.to_vec()
}
