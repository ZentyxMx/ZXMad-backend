//! Tauri commands of the MAD tab. Inputs are validated here or in the brain; outputs are
//! plain data the frontend renders as text.

use std::path::PathBuf;
use std::sync::Arc;

use serde::{Deserialize, Serialize};
use tauri::State;
use tauri_plugin_opener::OpenerExt;

use super::agents::AgentInfo;
use super::approvals::Answer;
use super::audit::AuditEntry;
use super::brain::SubmitRequest;
use super::events::{ApprovalView, QuestionView};
use super::goal::{Attachment, Goal, GoalSummary};
use super::rag::{CollectionInfo, Hit};
use super::settings::Autonomy;
use super::store::valid_goal_id;
use crate::AppState;
use crate::error::{AppError, AppResult};

fn check_id(id: &str) -> AppResult<()> {
    if valid_goal_id(id) { Ok(()) } else { Err(AppError::invalid("invalid id")) }
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SubmitInput {
    pub text: String,
    #[serde(default)]
    pub attachments: Vec<Attachment>,
    pub project_root: Option<String>,
    pub autonomy: Option<Autonomy>,
    pub budget_usd: Option<f64>,
}

#[tauri::command]
pub fn mad_submit(state: State<'_, Arc<AppState>>, input: SubmitInput) -> AppResult<String> {
    state.brain.submit(SubmitRequest {
        text: input.text,
        attachments: input.attachments,
        project_root: input.project_root,
        autonomy: input.autonomy,
        budget_usd: input.budget_usd,
    })
}

#[tauri::command]
pub fn mad_agents(state: State<'_, Arc<AppState>>) -> Vec<AgentInfo> {
    state.brain.agents()
}

#[tauri::command]
pub fn mad_goals(state: State<'_, Arc<AppState>>) -> Vec<GoalSummary> {
    state.brain.goals()
}

#[tauri::command]
pub fn mad_goal(state: State<'_, Arc<AppState>>, goal_id: String) -> AppResult<Goal> {
    check_id(&goal_id)?;
    state.brain.goal(&goal_id)
}

#[derive(Serialize)]
pub struct Pending {
    approvals: Vec<ApprovalView>,
    questions: Vec<QuestionView>,
}

#[tauri::command]
pub fn mad_pending(state: State<'_, Arc<AppState>>) -> Pending {
    let (approvals, questions) = state.brain.pending();
    Pending { approvals, questions }
}

#[tauri::command]
pub fn mad_execute(state: State<'_, Arc<AppState>>, goal_id: String) -> AppResult<()> {
    check_id(&goal_id)?;
    state.brain.execute(&goal_id)
}

#[tauri::command]
pub fn mad_cancel_goal(state: State<'_, Arc<AppState>>, goal_id: String) -> AppResult<()> {
    check_id(&goal_id)?;
    state.brain.cancel_goal(&goal_id)
}

#[tauri::command]
pub fn mad_cancel_task(state: State<'_, Arc<AppState>>, goal_id: String, task_id: String) -> AppResult<()> {
    check_id(&goal_id)?;
    state.brain.cancel_task(&goal_id, &task_id)
}

#[tauri::command]
pub fn mad_retry_task(state: State<'_, Arc<AppState>>, goal_id: String, task_id: String) -> AppResult<()> {
    check_id(&goal_id)?;
    state.brain.retry_task(&goal_id, &task_id)
}

#[tauri::command]
pub fn mad_reply(state: State<'_, Arc<AppState>>, question_id: String, text: String) -> bool {
    state.brain.reply(&question_id, &text)
}

#[tauri::command]
pub fn mad_approve(state: State<'_, Arc<AppState>>, approval_id: String, allow: bool) -> bool {
    state.brain.approve(&approval_id, if allow { Answer::Allow } else { Answer::Deny })
}

#[tauri::command]
pub fn mad_delete_goal(state: State<'_, Arc<AppState>>, goal_id: String) -> AppResult<()> {
    check_id(&goal_id)?;
    state.brain.delete_goal(&goal_id)
}

#[tauri::command]
pub fn mad_audit(state: State<'_, Arc<AppState>>, goal_id: String) -> AppResult<Vec<AuditEntry>> {
    state.brain.audit(&goal_id)
}

#[tauri::command]
pub fn mad_artifact_read(state: State<'_, Arc<AppState>>, goal_id: String, artifact_id: String) -> AppResult<String> {
    check_id(&goal_id)?;
    let artifact = state.brain.artifact(&goal_id, &artifact_id)?;
    state.brain.artifacts.read_text(&artifact)
}

#[tauri::command]
pub fn mad_artifact_reveal(app: tauri::AppHandle, state: State<'_, Arc<AppState>>, goal_id: String, artifact_id: String) -> AppResult<()> {
    check_id(&goal_id)?;
    let artifact = state.brain.artifact(&goal_id, &artifact_id)?;
    let path = state.brain.artifacts.inside(&artifact.path)?;
    app.opener()
        .reveal_item_in_dir(path)
        .map_err(|_| AppError::Internal("could not open the folder".into()))
}

#[tauri::command]
pub fn mad_artifact_save(state: State<'_, Arc<AppState>>, goal_id: String, artifact_id: String, dest: String) -> AppResult<()> {
    check_id(&goal_id)?;
    let artifact = state.brain.artifact(&goal_id, &artifact_id)?;
    state.brain.artifacts.save_as(&artifact, &PathBuf::from(dest))
}

/// Opens a knowledge-base source file in the system's default app, only inside a project
/// folder of Settings and never a blocked file.
#[tauri::command]
pub fn mad_open_source(app: tauri::AppHandle, state: State<'_, Arc<AppState>>, root: String, source: String) -> AppResult<()> {
    let settings = state.settings.get();
    let roots = settings.roots();
    let in_settings = roots.iter().any(|r| r.canonicalize().ok() == PathBuf::from(&root).canonicalize().ok());
    let artifacts_root = state.brain.artifacts.root().canonicalize().ok();
    let is_artifacts = artifacts_root.is_some() && PathBuf::from(&root).canonicalize().ok() == artifacts_root;
    if !(in_settings || is_artifacts) {
        return Err(AppError::invalid("that folder is not a knowledge source"));
    }
    let sandbox = crate::workspace::Sandbox::new([PathBuf::from(&root)]);
    let path = sandbox.resolve_existing(&source).map_err(|e| AppError::invalid(e.to_string()))?;
    app.opener()
        .open_path(path.to_string_lossy(), None::<&str>)
        .map_err(|_| AppError::Internal("could not open the file".into()))
}

#[tauri::command]
pub fn kb_list(state: State<'_, Arc<AppState>>) -> Vec<CollectionInfo> {
    state.brain.knowledge()
}

#[tauri::command]
pub async fn kb_reindex(state: State<'_, Arc<AppState>>) -> AppResult<Vec<CollectionInfo>> {
    let brain = state.brain.clone();
    brain.sync_knowledge(true).await;
    Ok(brain.knowledge())
}

#[tauri::command]
pub fn kb_cancel(state: State<'_, Arc<AppState>>, id: String) {
    state.brain.kb.cancel(&id);
}

#[tauri::command]
pub fn kb_remove(state: State<'_, Arc<AppState>>, id: String) -> AppResult<()> {
    state.brain.remove_collection(&id)
}

#[tauri::command]
pub async fn kb_search(state: State<'_, Arc<AppState>>, query: String, k: Option<usize>) -> AppResult<Vec<Hit>> {
    let query: String = query.trim().chars().take(500).collect();
    if query.is_empty() {
        return Ok(Vec::new());
    }
    Ok(state.brain.search_knowledge(&query, k.unwrap_or(8)).await)
}
