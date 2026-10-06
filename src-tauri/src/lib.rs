//! MADI desktop app. MAD, the multi-agent RAG brain, lives in [`mad`].

mod atomic;
mod catalog;
mod chat;
mod commands;
mod error;
mod llm;
mod mad;
mod paths;
mod secrets;
mod settings;
mod workspace;

#[cfg(test)]
mod live_tests;

use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};

use tauri::{Emitter as _, Manager};
use tokio_util::sync::CancellationToken;

use crate::error::{AppError, AppResult};
use crate::llm::LlmChain;
use crate::mad::brain::{Brain, SettingsSource};
use crate::mad::events::{CHANNEL, Emitter, MadEvent};
use crate::mad::remote::{RawEmitter, Remote};
use crate::secrets::Secrets;
use crate::settings::SettingsStore;

pub struct AppState {
    pub data_dir: PathBuf,
    pub secrets: Arc<Secrets>,
    pub settings: Arc<SettingsStore>,
    pub llm: Arc<LlmChain>,
    pub brain: Arc<Brain>,
    /// Organization MAD server; when enabled, MAD commands go there.
    pub remote: Arc<Remote>,
    chats: Mutex<HashMap<String, CancellationToken>>,
}

impl AppState {
    fn init(emit: Emitter, raw: RawEmitter) -> AppResult<Self> {
        let data_dir = paths::data_dir()?;
        std::fs::create_dir_all(&data_dir)?;
        let secrets = Arc::new(Secrets::os());
        let settings = Arc::new(SettingsStore::load(&data_dir));
        let llm = Arc::new(
            LlmChain::new(secrets.clone())
                .map_err(|_| AppError::Internal("could not create the HTTP client".into()))?,
        );
        let source: SettingsSource = {
            let settings = settings.clone();
            Arc::new(move || settings.get())
        };
        let brain = Brain::new(&data_dir.join("mad"), llm.clone(), source, emit);
        let server = {
            let settings = settings.clone();
            Arc::new(move || settings.get().mad.server)
        };
        let remote = Remote::new(secrets.clone(), server, raw)?;
        Ok(Self {
            data_dir,
            secrets,
            settings,
            llm,
            brain,
            remote,
            chats: Mutex::new(HashMap::new()),
        })
    }

    fn chats(&self) -> std::sync::MutexGuard<'_, HashMap<String, CancellationToken>> {
        self.chats.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn register_chat(&self, id: &str, token: CancellationToken) {
        if let Some(previous) = self.chats().insert(id.to_string(), token) {
            previous.cancel();
        }
    }

    pub fn unregister_chat(&self, id: &str) {
        self.chats().remove(id);
    }

    pub fn cancel_chat(&self, id: &str) {
        if let Some(token) = self.chats().remove(id) {
            token.cancel();
        }
    }

    /// Keeps the knowledge base in line with the project folders, in the background.
    pub fn sync_knowledge(&self) {
        let brain = self.brain.clone();
        tauri::async_runtime::spawn(async move {
            brain.sync_knowledge(false).await;
        });
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let builder = tauri::Builder::default()
        .plugin(
            tauri_plugin_log::Builder::new()
                .level(log::LevelFilter::Info)
                .build(),
        )
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .setup(|app| {
            let handle = app.handle().clone();
            let emit: Emitter = Arc::new(move |event: MadEvent| {
                if let Err(e) = handle.emit(CHANNEL, event) {
                    log::warn!("mad event not delivered: {e}");
                }
            });
            let handle = app.handle().clone();
            let raw: RawEmitter = Arc::new(move |event: serde_json::Value| {
                if let Err(e) = handle.emit(CHANNEL, event) {
                    log::warn!("mad server event not delivered: {e}");
                }
            });
            let state = AppState::init(emit, raw).map_err(|e| Box::new(e) as Box<dyn std::error::Error>)?;
            log::info!("MADI started");
            state.sync_knowledge();
            state.remote.sync();
            app.manage(Arc::new(state));
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            commands::settings_get,
            commands::settings_save,
            commands::secrets_status,
            commands::secret_set,
            commands::secret_delete,
            commands::providers_status,
            commands::catalog_text_models,
            chat::chat_send,
            chat::chat_cancel,
            mad::commands::mad_submit,
            mad::commands::mad_agents,
            mad::commands::mad_goals,
            mad::commands::mad_goal,
            mad::commands::mad_pending,
            mad::commands::mad_execute,
            mad::commands::mad_cancel_goal,
            mad::commands::mad_cancel_task,
            mad::commands::mad_retry_task,
            mad::commands::mad_reply,
            mad::commands::mad_approve,
            mad::commands::mad_delete_goal,
            mad::commands::mad_audit,
            mad::commands::mad_artifact_read,
            mad::commands::mad_artifact_reveal,
            mad::commands::mad_artifact_save,
            mad::commands::mad_open_source,
            mad::commands::kb_list,
            mad::commands::kb_reindex,
            mad::commands::kb_cancel,
            mad::commands::kb_remove,
            mad::commands::kb_search,
            mad::commands::mad_remote_status,
        ]);
    if let Err(e) = builder.run(tauri::generate_context!()) {
        eprintln!("MADI could not start: {e}");
        std::process::exit(1);
    }
}
