//! Tauri commands of the MAD tab. Inputs are validated here or in the brain; outputs are
//! plain data the frontend renders as text.

use std::path::PathBuf;
use std::sync::Arc;

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use tauri::State;
use tauri_plugin_opener::OpenerExt;

use super::agents::AgentInfo;
use super::approvals::Answer;
use super::audit::AuditEntry;
use super::brain::SubmitRequest;
use super::events::{ApprovalView, QuestionView};
use super::goal::{Attachment, Goal, GoalSummary};
use super::rag::{CollectionInfo, Hit};
use super::remote::{RemoteStatus, safe_segment};
use super::settings::Autonomy;
use super::store::valid_goal_id;
use crate::AppState;
use crate::error::{AppError, AppResult};

fn check_id(id: &str) -> AppResult<()> {
    if valid_goal_id(id) { Ok(()) } else { Err(AppError::invalid("invalid id")) }
}

/// Result of a MAD command: typed data from the local brain, or the server's JSON (the
/// frontend validates both the same way).
#[derive(Serialize)]
#[serde(untagged)]
pub enum Reply<T> {
    Local(T),
    Remote(Value),
}

fn ok_flag(v: &Value) -> bool {
    v.get("ok").and_then(Value::as_bool).unwrap_or(false)
}

const NOT_ON_SERVER: &str = "not available while MAD runs on the server";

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
pub async fn mad_submit(state: State<'_, Arc<AppState>>, input: SubmitInput) -> AppResult<String> {
    if state.remote.enabled() {
        // The server applies its own token budget and works on the department's knowledge
        // base, so the local folder and USD budget do not travel.
        let body = json!({
            "text": input.text,
            "attachments": input.attachments,
            "autonomy": input.autonomy,
            "locale": state.settings.get().locale,
        });
        let v = state.remote.post(&["v1", "goals"], body).await?;
        let id = v.get("id").and_then(Value::as_str).unwrap_or_default().to_string();
        check_id(&id)?;
        return Ok(id);
    }
    state.brain.submit(SubmitRequest {
        text: input.text,
        attachments: input.attachments,
        project_root: input.project_root,
        autonomy: input.autonomy,
        budget_usd: input.budget_usd,
    })
}

#[tauri::command]
pub async fn mad_agents(state: State<'_, Arc<AppState>>) -> AppResult<Reply<Vec<AgentInfo>>> {
    if state.remote.enabled() {
        return Ok(Reply::Remote(state.remote.get(&["v1", "agents"]).await?));
    }
    Ok(Reply::Local(state.brain.agents()))
}

#[tauri::command]
pub async fn mad_goals(state: State<'_, Arc<AppState>>) -> AppResult<Reply<Vec<GoalSummary>>> {
    if state.remote.enabled() {
        return Ok(Reply::Remote(state.remote.get(&["v1", "goals"]).await?));
    }
    Ok(Reply::Local(state.brain.goals()))
}

#[tauri::command]
pub async fn mad_goal(state: State<'_, Arc<AppState>>, goal_id: String) -> AppResult<Reply<Goal>> {
    check_id(&goal_id)?;
    if state.remote.enabled() {
        return Ok(Reply::Remote(state.remote.get(&["v1", "goals", &goal_id]).await?));
    }
    state.brain.goal(&goal_id).map(Reply::Local)
}

#[derive(Serialize)]
pub struct Pending {
    approvals: Vec<ApprovalView>,
    questions: Vec<QuestionView>,
}

#[tauri::command]
pub async fn mad_pending(state: State<'_, Arc<AppState>>) -> AppResult<Reply<Pending>> {
    if state.remote.enabled() {
        return Ok(Reply::Remote(state.remote.get(&["v1", "pending"]).await?));
    }
    let (approvals, questions) = state.brain.pending();
    Ok(Reply::Local(Pending { approvals, questions }))
}

/// Posts a goal action (`execute`, `cancel`) to the server, or runs it locally.
async fn goal_action(state: &AppState, goal_id: &str, action: &str, local: impl FnOnce() -> AppResult<()>) -> AppResult<()> {
    check_id(goal_id)?;
    if state.remote.enabled() {
        state.remote.post(&["v1", "goals", goal_id, action], json!({})).await?;
        return Ok(());
    }
    local()
}

async fn task_action(
    state: &AppState,
    goal_id: &str,
    task_id: &str,
    action: &str,
    local: impl FnOnce() -> AppResult<()>,
) -> AppResult<()> {
    check_id(goal_id)?;
    if state.remote.enabled() {
        let task_id = safe_segment(task_id)?;
        state.remote.post(&["v1", "goals", goal_id, "tasks", task_id, action], json!({})).await?;
        return Ok(());
    }
    local()
}

#[tauri::command]
pub async fn mad_execute(state: State<'_, Arc<AppState>>, goal_id: String) -> AppResult<()> {
    goal_action(&state, &goal_id, "execute", || state.brain.execute(&goal_id)).await
}

#[tauri::command]
pub async fn mad_cancel_goal(state: State<'_, Arc<AppState>>, goal_id: String) -> AppResult<()> {
    goal_action(&state, &goal_id, "cancel", || state.brain.cancel_goal(&goal_id)).await
}

#[tauri::command]
pub async fn mad_cancel_task(state: State<'_, Arc<AppState>>, goal_id: String, task_id: String) -> AppResult<()> {
    task_action(&state, &goal_id, &task_id, "cancel", || state.brain.cancel_task(&goal_id, &task_id)).await
}

#[tauri::command]
pub async fn mad_retry_task(state: State<'_, Arc<AppState>>, goal_id: String, task_id: String) -> AppResult<()> {
    task_action(&state, &goal_id, &task_id, "retry", || state.brain.retry_task(&goal_id, &task_id)).await
}

#[tauri::command]
pub async fn mad_reply(state: State<'_, Arc<AppState>>, question_id: String, text: String) -> AppResult<bool> {
    if state.remote.enabled() {
        let id = safe_segment(&question_id)?;
        let v = state.remote.post(&["v1", "questions", id, "reply"], json!({ "text": text })).await?;
        return Ok(ok_flag(&v));
    }
    Ok(state.brain.reply(&question_id, &text))
}

#[tauri::command]
pub async fn mad_approve(state: State<'_, Arc<AppState>>, approval_id: String, allow: bool) -> AppResult<bool> {
    if state.remote.enabled() {
        let id = safe_segment(&approval_id)?;
        let v = state.remote.post(&["v1", "approvals", id], json!({ "allow": allow })).await?;
        return Ok(ok_flag(&v));
    }
    Ok(state.brain.approve(&approval_id, if allow { Answer::Allow } else { Answer::Deny }))
}

#[tauri::command]
pub async fn mad_delete_goal(state: State<'_, Arc<AppState>>, goal_id: String) -> AppResult<()> {
    check_id(&goal_id)?;
    if state.remote.enabled() {
        state.remote.delete(&["v1", "goals", &goal_id]).await?;
        return Ok(());
    }
    state.brain.delete_goal(&goal_id)
}

#[tauri::command]
pub async fn mad_audit(state: State<'_, Arc<AppState>>, goal_id: String) -> AppResult<Reply<Vec<AuditEntry>>> {
    check_id(&goal_id)?;
    if state.remote.enabled() {
        return Ok(Reply::Remote(state.remote.get(&["v1", "goals", &goal_id, "audit"]).await?));
    }
    state.brain.audit(&goal_id).map(Reply::Local)
}

async fn remote_artifact_text(state: &AppState, goal_id: &str, artifact_id: &str) -> AppResult<String> {
    let id = safe_segment(artifact_id)?;
    let v = state.remote.get(&["v1", "goals", goal_id, "artifacts", id]).await?;
    v.get("text")
        .and_then(Value::as_str)
        .map(str::to_string)
        .ok_or_else(|| AppError::Data("invalid response from the MAD server".into()))
}

#[tauri::command]
pub async fn mad_artifact_read(state: State<'_, Arc<AppState>>, goal_id: String, artifact_id: String) -> AppResult<String> {
    check_id(&goal_id)?;
    if state.remote.enabled() {
        return remote_artifact_text(&state, &goal_id, &artifact_id).await;
    }
    let artifact = state.brain.artifact(&goal_id, &artifact_id)?;
    state.brain.artifacts.read_text(&artifact)
}

#[tauri::command]
pub fn mad_artifact_reveal(app: tauri::AppHandle, state: State<'_, Arc<AppState>>, goal_id: String, artifact_id: String) -> AppResult<()> {
    check_id(&goal_id)?;
    if state.remote.enabled() {
        return Err(AppError::invalid(NOT_ON_SERVER));
    }
    let artifact = state.brain.artifact(&goal_id, &artifact_id)?;
    let path = state.brain.artifacts.inside(&artifact.path)?;
    app.opener()
        .reveal_item_in_dir(path)
        .map_err(|_| AppError::Internal("could not open the folder".into()))
}

/// `dest` comes from the native save dialog: choosing it is the user's confirmation.
#[tauri::command]
pub async fn mad_artifact_save(state: State<'_, Arc<AppState>>, goal_id: String, artifact_id: String, dest: String) -> AppResult<()> {
    check_id(&goal_id)?;
    if state.remote.enabled() {
        let dest = PathBuf::from(dest);
        let name = dest.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
        if !dest.is_absolute() || name.is_empty() || crate::workspace::is_blocked_for_write(&dest) {
            return Err(AppError::invalid("that destination is not allowed"));
        }
        let text = remote_artifact_text(&state, &goal_id, &artifact_id).await?;
        crate::atomic::write_atomic(&dest, text.as_bytes())?;
        return Ok(());
    }
    let artifact = state.brain.artifact(&goal_id, &artifact_id)?;
    state.brain.artifacts.save_as(&artifact, &PathBuf::from(dest))
}

/// Opens a knowledge-base source file in the system's default app, only inside a project
/// folder of Settings and never a blocked file.
#[tauri::command]
pub fn mad_open_source(app: tauri::AppHandle, state: State<'_, Arc<AppState>>, root: String, source: String) -> AppResult<()> {
    if state.remote.enabled() {
        return Err(AppError::invalid(NOT_ON_SERVER));
    }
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
pub async fn kb_list(state: State<'_, Arc<AppState>>) -> AppResult<Reply<Vec<CollectionInfo>>> {
    if state.remote.enabled() {
        return Ok(Reply::Remote(state.remote.get(&["v1", "kb"]).await?));
    }
    Ok(Reply::Local(state.brain.knowledge()))
}

/// On the server, documents are indexed when uploaded: this only refreshes the list.
#[tauri::command]
pub async fn kb_reindex(state: State<'_, Arc<AppState>>) -> AppResult<Reply<Vec<CollectionInfo>>> {
    if state.remote.enabled() {
        return Ok(Reply::Remote(state.remote.get(&["v1", "kb"]).await?));
    }
    let brain = state.brain.clone();
    brain.sync_knowledge(true).await;
    Ok(Reply::Local(brain.knowledge()))
}

#[tauri::command]
pub fn kb_cancel(state: State<'_, Arc<AppState>>, id: String) {
    if !state.remote.enabled() {
        state.brain.kb.cancel(&id);
    }
}

#[tauri::command]
pub fn kb_remove(state: State<'_, Arc<AppState>>, id: String) -> AppResult<()> {
    if state.remote.enabled() {
        return Err(AppError::invalid(NOT_ON_SERVER));
    }
    state.brain.remove_collection(&id)
}

#[tauri::command]
pub async fn kb_search(state: State<'_, Arc<AppState>>, query: String, k: Option<usize>) -> AppResult<Reply<Vec<Hit>>> {
    let query: String = query.trim().chars().take(500).collect();
    if query.is_empty() {
        return Ok(Reply::Local(Vec::new()));
    }
    let k = k.unwrap_or(8).clamp(1, 30);
    if state.remote.enabled() {
        let body = json!({ "query": query, "k": k });
        return Ok(Reply::Remote(state.remote.post(&["v1", "kb", "search"], body).await?));
    }
    Ok(Reply::Local(state.brain.search_knowledge(&query, k).await))
}

#[tauri::command]
pub fn mad_remote_status(state: State<'_, Arc<AppState>>) -> RemoteStatus {
    state.remote.status()
}
