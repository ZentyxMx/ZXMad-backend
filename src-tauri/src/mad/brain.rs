//! MAD's orchestrator: goal → plan (validated task graph) → specialists in parallel →
//! cited synthesis → verification against the evidence. Failures are retried on another
//! provider, budgets pause and ask, everything is cancellable and persisted.

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::Duration;

use futures_util::future::BoxFuture;
use tokio::task::JoinSet;
use tokio_util::sync::CancellationToken;

use super::agents::{AgentCtx, AgentEnv, AgentError, AgentInfo, AgentOutput, Registry, TaskHooks, TaskInput, Upstream};
use super::approvals::{Answer, Approvals, Questions};
use super::artifacts::ArtifactStore;
use super::audit::{AuditEntry, AuditKind, AuditLog};
use super::budget::{self, DayBudget, Limit};
use super::events::{ApprovalKind, ApprovalView, Emitter, MadEvent, QuestionView};
use super::evidence::{EvidenceBank, cited_ids};
use super::goal::{
    Artifact, ArtifactKind, Attachment, Evidence, Goal, GoalState, GoalSummary, LogKind, LogLine, MAX_RESULT_CHARS, Task,
    TaskKind, TaskState, title_from,
};
use super::plan::parse_plan;
use super::policy::{Action, Decision, decide};
use super::prompts;
use super::rag::embed::{EmbedConfig, NVIDIA_RERANK_MODEL, NVIDIA_RERANK_URL, NvidiaEmbedder};
use super::rag::rerank::{NvidiaReranker, RerankConfig};
use super::rag::store::CollectionKind;
use super::rag::{ARTIFACTS_COLLECTION, CollectionInfo, KnowledgeBase, now_ms, project_collection_id};
use super::settings::Autonomy;
use super::store::{GoalStore, valid_goal_id};
use crate::catalog::{self, Purpose};
use crate::error::{AppError, AppResult};
use crate::llm::dialog::DialogEvent;
use crate::llm::{ChainError, Effort, LlmChain, LlmRequest, LlmTurn, Message, ProviderId, Route, Usage};
use crate::secrets::SecretKey;
use crate::settings::Settings;
use crate::workspace::Sandbox;

pub type SettingsSource = Arc<dyn Fn() -> Settings + Send + Sync>;

pub const MAX_GOAL_CHARS: usize = 20_000;
pub const MAX_ATTACHMENTS: usize = 5;
pub const MAX_ATTACHMENT_CHARS: usize = 200_000;

#[derive(Debug, Clone, Default)]
pub struct SubmitRequest {
    pub text: String,
    pub attachments: Vec<Attachment>,
    pub project_root: Option<String>,
    pub autonomy: Option<Autonomy>,
    pub budget_usd: Option<f64>,
}

pub struct GoalRun {
    goal: Mutex<Goal>,
    cancel: Mutex<CancellationToken>,
    tasks: Mutex<HashMap<String, CancellationToken>>,
    bank: EvidenceBank,
    running: AtomicBool,
}

impl GoalRun {
    fn new(goal: Goal) -> Self {
        let bank = EvidenceBank::new(goal.evidence.clone());
        Self {
            goal: Mutex::new(goal),
            cancel: Mutex::new(CancellationToken::new()),
            tasks: Mutex::new(HashMap::new()),
            bank,
            running: AtomicBool::new(false),
        }
    }

    fn goal(&self) -> MutexGuard<'_, Goal> {
        self.goal.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn snapshot(&self) -> Goal {
        self.goal().clone()
    }

    fn cancel_token(&self) -> CancellationToken {
        self.cancel.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    fn task_tokens(&self) -> MutexGuard<'_, HashMap<String, CancellationToken>> {
        self.tasks.lock().unwrap_or_else(|e| e.into_inner())
    }
}

/// Task as sent in events: without its log (logs travel as `Log` events).
fn light(task: &Task) -> Task {
    Task { log: Vec::new(), ..task.clone() }
}

fn clip(s: &str, max: usize) -> String {
    if s.chars().count() <= max {
        s.to_string()
    } else {
        s.chars().take(max - 1).collect::<String>() + "…"
    }
}

pub struct Brain {
    llm: Arc<LlmChain>,
    pub kb: Arc<KnowledgeBase>,
    registry: Registry,
    store: GoalStore,
    pub artifacts: Arc<ArtifactStore>,
    audit: AuditLog,
    day: DayBudget,
    approvals: Approvals,
    questions: Questions,
    emit: Emitter,
    settings: SettingsSource,
    runs: Mutex<HashMap<String, Arc<GoalRun>>>,
    kb_sync: tokio::sync::Mutex<()>,
}

fn spawn<F>(fut: F)
where
    F: std::future::Future<Output = ()> + Send + 'static,
{
    match tokio::runtime::Handle::try_current() {
        Ok(handle) => {
            handle.spawn(fut);
        }
        Err(_) => {
            tauri::async_runtime::spawn(fut);
        }
    }
}

impl Brain {
    pub fn new(mad_dir: &Path, llm: Arc<LlmChain>, settings: SettingsSource, emit: Emitter) -> Arc<Self> {
        let store = GoalStore::new(mad_dir.join("goals"));
        let artifacts = Arc::new(ArtifactStore::new(mad_dir.join("artifacts")));
        let audit = AuditLog::new(mad_dir.join("audit"));
        let (goals, extra) = store.load_all(now_ms());
        for id in extra {
            let _ = store.delete(&id);
            let _ = artifacts.remove_goal(&id);
            audit.remove(&id);
        }
        let runs = goals.into_iter().map(|g| (g.id.clone(), Arc::new(GoalRun::new(g)))).collect();
        Arc::new(Self {
            llm,
            kb: Arc::new(KnowledgeBase::open(mad_dir.join("kb"))),
            registry: Registry::builtin(),
            store,
            artifacts,
            audit,
            day: DayBudget::load(mad_dir.join("spend.json")),
            approvals: Approvals::default(),
            questions: Questions::default(),
            emit,
            settings,
            runs: Mutex::new(runs),
            kb_sync: tokio::sync::Mutex::new(()),
        })
    }

    fn runs(&self) -> MutexGuard<'_, HashMap<String, Arc<GoalRun>>> {
        self.runs.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn run_of(&self, id: &str) -> AppResult<Arc<GoalRun>> {
        self.runs().get(id).cloned().ok_or_else(|| AppError::NotFound("goal".into()))
    }

    // ---- queries -------------------------------------------------------------------------

    pub fn agents(&self) -> Vec<AgentInfo> {
        self.registry.infos()
    }

    pub fn goals(&self) -> Vec<GoalSummary> {
        let mut list: Vec<GoalSummary> = self.runs().values().map(|r| r.goal().summary()).collect();
        list.sort_by_key(|g| std::cmp::Reverse(g.created_at));
        list
    }

    pub fn goal(&self, id: &str) -> AppResult<Goal> {
        Ok(self.run_of(id)?.snapshot())
    }

    pub fn audit(&self, id: &str) -> AppResult<Vec<AuditEntry>> {
        if !valid_goal_id(id) {
            return Err(AppError::invalid("invalid goal id"));
        }
        Ok(self.audit.read(id))
    }

    pub fn pending(&self) -> (Vec<ApprovalView>, Vec<QuestionView>) {
        (self.approvals.views(), self.questions.views())
    }

    pub fn artifact(&self, goal_id: &str, artifact_id: &str) -> AppResult<Artifact> {
        self.run_of(goal_id)?
            .goal()
            .artifacts
            .iter()
            .find(|a| a.id == artifact_id)
            .cloned()
            .ok_or_else(|| AppError::NotFound("artifact".into()))
    }

    // ---- helpers ---------------------------------------------------------------------------

    fn persist(&self, run: &GoalRun) {
        let goal = run.snapshot();
        if let Err(e) = self.store.save(&goal) {
            log::warn!("goal not saved: id={} error={e}", goal.id);
        }
    }

    fn emit_goal(&self, run: &GoalRun) {
        let summary = run.goal().summary();
        (self.emit)(MadEvent::Goal { goal: summary });
    }

    fn emit_task(&self, run: &GoalRun, task_id: &str) {
        let (goal_id, task) = {
            let g = run.goal();
            (g.id.clone(), g.task(task_id).map(light))
        };
        if let Some(task) = task {
            (self.emit)(MadEvent::Task { goal_id, task: Box::new(task) });
        }
    }

    fn set_state(&self, run: &GoalRun, state: GoalState) {
        {
            let mut g = run.goal();
            g.state = state;
            g.updated_at = now_ms();
        }
        self.emit_goal(run);
        self.persist(run);
    }

    fn update_task(&self, run: &GoalRun, task_id: &str, f: impl FnOnce(&mut Task)) {
        {
            let mut g = run.goal();
            g.updated_at = now_ms();
            if let Some(t) = g.task_mut(task_id) {
                f(t);
            }
        }
        self.emit_task(run, task_id);
    }

    fn task_log(&self, run: &GoalRun, task_id: &str, kind: LogKind, text: &str) {
        let (goal_id, line) = {
            let mut g = run.goal();
            let goal_id = g.id.clone();
            let line = g
                .task_mut(task_id)
                .map(|t| t.push_log(LogLine { at: now_ms(), kind, text: text.to_string() }));
            (goal_id, line)
        };
        if let Some(line) = line {
            (self.emit)(MadEvent::Log { goal_id, task_id: task_id.to_string(), line });
        }
    }

    fn record(&self, run: &GoalRun, kind: AuditKind, task_id: Option<&str>, detail: impl Into<String>) {
        let id = run.goal().id.clone();
        self.audit.record(&id, kind, task_id, detail);
    }

    fn cascade(&self, run: &GoalRun) {
        let changed = run.goal().cascade_blocked(now_ms());
        for id in changed {
            self.emit_task(run, &id);
        }
    }

    /// Adds the cost of one model call to the task, the goal and the day.
    fn account(&self, run: &GoalRun, task_id: Option<&str>, provider: ProviderId, model: &str, usage: Usage) {
        let cost = catalog::cost_usd(provider, model, &usage);
        let now = now_ms();
        let day_spent = self.day.add(cost, now);
        let settings = (self.settings)();
        let (goal_id, spent, budget, total) = {
            let mut g = run.goal();
            g.spent_usd += cost;
            g.usage += usage;
            if let Some(t) = task_id.and_then(|id| g.task_mut(id)) {
                t.cost_usd += cost;
                t.usage += usage;
                t.provider = Some(provider);
                t.model = Some(model.to_string());
            }
            (g.id.clone(), g.spent_usd, g.budget_usd, g.usage)
        };
        (self.emit)(MadEvent::Cost {
            goal_id,
            spent_usd: spent,
            budget_usd: budget,
            day_spent_usd: day_spent,
            day_budget_usd: settings.mad.daily_budget_usd,
            usage: total,
        });
        if let Some(t) = task_id {
            self.emit_task(run, t);
        }
        self.record(
            run,
            AuditKind::Model,
            task_id,
            format!(
                "{} {model} in={} out={} usd={cost:.4}",
                provider.as_str(),
                usage.input_tokens,
                usage.output_tokens
            ),
        );
    }

    fn limit(&self, run: &GoalRun) -> Option<Limit> {
        let settings = (self.settings)();
        let g = run.goal();
        budget::check(
            g.spent_usd,
            g.budget_usd,
            self.day.spent(now_ms()),
            settings.mad.daily_budget_usd,
            g.allow_over_daily,
        )
    }

    /// Pauses the goal and asks to raise the budget. True when the user allows it.
    async fn ask_budget(&self, run: &GoalRun) -> bool {
        let Some(limit) = self.limit(run) else { return true };
        let (goal_id, budget_usd) = {
            let g = run.goal();
            (g.id.clone(), g.budget_usd)
        };
        let (spent, budget, proposed, daily) = match limit {
            Limit::Goal { spent, budget } => (spent, budget, spent + budget.max(0.5), false),
            Limit::Daily { spent, budget } => (spent, budget, budget_usd, true),
        };
        let id = format!("ap-{}", uuid::Uuid::new_v4().simple());
        let view = ApprovalView {
            id: id.clone(),
            goal_id: goal_id.clone(),
            task_id: None,
            kind: ApprovalKind::Budget { spent_usd: spent, budget_usd: budget, proposed_usd: proposed, daily },
            created_at: now_ms(),
        };
        let rx = self.approvals.open(&id, &goal_id, view.clone());
        let previous = run.goal().state;
        self.set_state(run, GoalState::Paused);
        (self.emit)(MadEvent::Approval { approval: view });
        let cancel = run.cancel_token();
        let answer = tokio::select! {
            a = rx => a.ok(),
            _ = cancel.cancelled() => None,
        };
        self.approvals.close(&id);
        (self.emit)(MadEvent::ApprovalClosed { id });
        let allowed = answer == Some(Answer::Allow);
        self.record(run, AuditKind::Approval, None, format!("budget: {}", if allowed { "allowed" } else { "denied" }));
        if allowed {
            let mut g = run.goal();
            if daily {
                g.allow_over_daily = true;
            } else {
                g.budget_usd = proposed;
            }
        }
        if !cancel.is_cancelled() {
            self.set_state(run, previous);
        }
        allowed
    }

    fn embed_config(&self, settings: &Settings) -> Option<EmbedConfig> {
        if !settings.mad.semantic_search {
            return None;
        }
        let key = self.llm.secrets().get_any(&[SecretKey::NvidiaApiKey, SecretKey::NvidiaMediaApiKey])?;
        Some(EmbedConfig { embedder: Arc::new(NvidiaEmbedder::default_model()), http: self.llm.http().clone(), key })
    }

    fn rerank_config(&self, settings: &Settings) -> Option<RerankConfig> {
        if !settings.mad.rerank {
            return None;
        }
        let key = self.llm.secrets().get_any(&[SecretKey::NvidiaApiKey, SecretKey::NvidiaMediaApiKey])?;
        Some(RerankConfig {
            reranker: Arc::new(NvidiaReranker { model: NVIDIA_RERANK_MODEL.into(), url: NVIDIA_RERANK_URL.into() }),
            http: self.llm.http().clone(),
            key,
        })
    }

    fn env(&self, settings: &Settings) -> AgentEnv {
        AgentEnv {
            llm: self.llm.clone(),
            kb: self.kb.clone(),
            embed: self.embed_config(settings),
            rerank: self.rerank_config(settings),
            artifacts: self.artifacts.clone(),
            roots: self.kb.list().into_iter().map(|c| (c.id, c.root)).collect(),
        }
    }

    /// The route for a purpose, keeping only providers with a key (all of them when none has
    /// one, so the error names what is missing), rotated on retries to reassign the task.
    fn route_for(&self, settings: &Settings, purpose: Purpose, attempt: u32) -> Route {
        let base = settings.router.for_purpose(purpose).route();
        let mut available: Vec<(ProviderId, String)> =
            base.0.iter().filter(|(p, _)| self.llm.available(*p)).cloned().collect();
        if available.is_empty() {
            return base;
        }
        let shift = (attempt.saturating_sub(1) as usize) % available.len();
        available.rotate_left(shift);
        Route(available)
    }

    // ---- commands --------------------------------------------------------------------------

    pub fn submit(self: &Arc<Self>, req: SubmitRequest) -> AppResult<String> {
        let text = req.text.trim().to_string();
        if text.is_empty() || text.chars().count() > MAX_GOAL_CHARS {
            return Err(AppError::invalid("the goal must have between 1 and 20000 characters"));
        }
        if req.attachments.len() > MAX_ATTACHMENTS {
            return Err(AppError::invalid("at most 5 attachments"));
        }
        let mut attachments = Vec::new();
        for a in req.attachments {
            if a.text.chars().count() > MAX_ATTACHMENT_CHARS {
                return Err(AppError::invalid("an attachment is too large"));
            }
            let name: String = a.name.chars().filter(|c| !c.is_control()).take(120).collect();
            attachments.push(Attachment { name, text: a.text });
        }
        let settings = (self.settings)();
        let project_root = req
            .project_root
            .filter(|r| settings.project_roots.contains(r))
            .or_else(|| settings.project_roots.first().cloned());
        let budget = req
            .budget_usd
            .filter(|b| b.is_finite() && *b >= 0.0)
            .map(|b| b.min(1_000.0))
            .unwrap_or(settings.mad.goal_budget_usd);
        let now = now_ms();
        let id = format!("g-{}", &uuid::Uuid::new_v4().simple().to_string()[..12]);
        let goal = Goal {
            id: id.clone(),
            title: title_from(&text),
            text,
            attachments,
            project_root,
            autonomy: req.autonomy.unwrap_or(settings.mad.autonomy),
            budget_usd: budget,
            allow_over_daily: false,
            locale: settings.locale,
            state: GoalState::Planning,
            created_at: now,
            updated_at: now,
            plan_summary: String::new(),
            tasks: Vec::new(),
            answer: None,
            verification: None,
            evidence: Vec::new(),
            artifacts: Vec::new(),
            spent_usd: 0.0,
            usage: Usage::default(),
            error: None,
        };
        let run = Arc::new(GoalRun::new(goal));
        self.runs().insert(id.clone(), run.clone());
        self.persist(&run);
        self.emit_goal(&run);
        {
            let g = run.goal();
            self.audit.record(&id, AuditKind::Goal, None, format!("submitted autonomy={:?} budget_usd={:.2}", g.autonomy, g.budget_usd));
        }
        log::info!("mad goal submitted: id={id}");
        self.start(run);
        Ok(id)
    }

    fn start(self: &Arc<Self>, run: Arc<GoalRun>) {
        if run.running.swap(true, Ordering::SeqCst) {
            return;
        }
        let brain = self.clone();
        spawn(async move {
            brain.clone().drive(run.clone()).await;
            run.running.store(false, Ordering::SeqCst);
        });
    }

    /// Advisor level: run a proposed plan after the user reviewed it.
    pub fn execute(self: &Arc<Self>, goal_id: &str) -> AppResult<()> {
        let run = self.run_of(goal_id)?;
        {
            let mut g = run.goal();
            if g.state != GoalState::Proposed {
                return Err(AppError::invalid("only a proposed plan can be executed"));
            }
            g.autonomy = Autonomy::Assistant;
        }
        self.record(&run, AuditKind::Approval, None, "plan approved by the user");
        self.start(run);
        Ok(())
    }

    pub fn cancel_goal(&self, goal_id: &str) -> AppResult<()> {
        let run = self.run_of(goal_id)?;
        run.cancel_token().cancel();
        for id in self.approvals.close_goal(goal_id) {
            (self.emit)(MadEvent::ApprovalClosed { id });
        }
        for id in self.questions.close_goal(goal_id) {
            (self.emit)(MadEvent::QuestionClosed { id });
        }
        if run.goal().state == GoalState::Proposed {
            self.finish_cancelled(&run);
        }
        self.record(&run, AuditKind::Goal, None, "cancelled by the user");
        Ok(())
    }

    pub fn cancel_task(&self, goal_id: &str, task_id: &str) -> AppResult<()> {
        let run = self.run_of(goal_id)?;
        if let Some(token) = run.task_tokens().get(task_id) {
            token.cancel();
            return Ok(());
        }
        let queued = run.goal().task(task_id).is_some_and(|t| t.state == TaskState::Queued);
        if queued {
            self.update_task(&run, task_id, |t| {
                t.state = TaskState::Cancelled;
                t.ended_at = Some(now_ms());
                t.error = Some("cancelled by the user".into());
            });
            self.cascade(&run);
            self.persist(&run);
        }
        Ok(())
    }

    /// Retries a failed or cancelled task of a finished goal; synthesis runs again.
    pub fn retry_task(self: &Arc<Self>, goal_id: &str, task_id: &str) -> AppResult<()> {
        let run = self.run_of(goal_id)?;
        let reset = {
            let mut g = run.goal();
            if g.state.is_active() || g.state == GoalState::Proposed {
                return Err(AppError::invalid("the goal is still running"));
            }
            let reset = g.reset_for_retry(task_id);
            if reset.is_empty() {
                return Err(AppError::invalid("only failed or cancelled tasks can be retried"));
            }
            g.tasks.retain(|t| t.kind == TaskKind::Planned);
            g.answer = None;
            g.verification = None;
            g.error = None;
            reset
        };
        *run.cancel.lock().unwrap_or_else(|e| e.into_inner()) = CancellationToken::new();
        let snapshot = run.snapshot();
        (self.emit)(MadEvent::Plan {
            goal_id: goal_id.to_string(),
            summary: snapshot.plan_summary.clone(),
            tasks: snapshot.tasks.iter().map(light).collect(),
        });
        self.record(&run, AuditKind::Task, Some(task_id), format!("retry requested ({} tasks reset)", reset.len()));
        self.start(run);
        Ok(())
    }

    pub fn reply(&self, question_id: &str, text: &str) -> bool {
        let text: String = text.trim().chars().take(4_000).collect();
        let ok = self.questions.answer(question_id, text);
        if ok {
            (self.emit)(MadEvent::QuestionClosed { id: question_id.to_string() });
        }
        ok
    }

    pub fn approve(&self, approval_id: &str, answer: Answer) -> bool {
        self.approvals.answer(approval_id, answer)
    }

    pub fn delete_goal(&self, goal_id: &str) -> AppResult<()> {
        let run = self.run_of(goal_id)?;
        if run.goal().state.is_active() {
            return Err(AppError::invalid("cancel the goal before deleting it"));
        }
        self.runs().remove(goal_id);
        self.store.delete(goal_id)?;
        self.artifacts.remove_goal(goal_id)?;
        self.audit.remove(goal_id);
        (self.emit)(MadEvent::GoalDeleted { goal_id: goal_id.to_string() });
        Ok(())
    }

    // ---- the run -------------------------------------------------------------------------

    async fn drive(self: Arc<Self>, run: Arc<GoalRun>) {
        if let Err(message) = self.drive_inner(&run).await {
            log::warn!("mad goal failed: id={} error={message}", run.goal().id);
            {
                let mut g = run.goal();
                g.error = Some(message.clone());
            }
            self.set_state(&run, GoalState::Failed);
            self.record(&run, AuditKind::Goal, None, format!("failed: {message}"));
            self.emit_done(&run);
        }
    }

    async fn drive_inner(self: &Arc<Self>, run: &Arc<GoalRun>) -> Result<(), String> {
        let needs_plan = run.goal().tasks.is_empty();
        if needs_plan {
            self.plan(run).await?;
            if run.goal().autonomy == Autonomy::Advisor {
                self.set_state(run, GoalState::Proposed);
                return Ok(());
            }
        }
        self.execute_tasks(run).await;
        if run.cancel_token().is_cancelled() {
            self.finish_cancelled(run);
            return Ok(());
        }
        self.finish(run).await
    }

    fn finish_cancelled(&self, run: &GoalRun) {
        {
            let mut g = run.goal();
            let now = now_ms();
            for t in g.tasks.iter_mut().filter(|t| !t.state.is_terminal()) {
                t.state = TaskState::Cancelled;
                t.ended_at = Some(now);
            }
        }
        let ids: Vec<String> = run.goal().tasks.iter().map(|t| t.id.clone()).collect();
        for id in ids {
            self.emit_task(run, &id);
        }
        self.set_state(run, GoalState::Cancelled);
        self.emit_done(run);
    }

    fn emit_done(&self, run: &GoalRun) {
        let g = run.goal();
        (self.emit)(MadEvent::Done {
            goal_id: g.id.clone(),
            state: g.state,
            answer: g.answer.clone(),
            verification: g.verification.clone(),
            error: g.error.clone(),
        });
    }

    fn describe_knowledge(&self) -> String {
        let list = self.kb.list();
        if list.is_empty() {
            return "empty (no folder indexed); retrieval agents will find nothing, prefer research on the project's files".into();
        }
        list.iter()
            .map(|c| {
                format!(
                    "{} ({}, {} files, {} excerpts{})",
                    c.name,
                    if c.kind == CollectionKind::Artifacts { "MAD's previous results" } else { "project" },
                    c.files,
                    c.chunks,
                    if c.semantic { ", semantic" } else { "" }
                )
            })
            .collect::<Vec<_>>()
            .join("; ")
    }

    fn chain_message(e: &ChainError) -> String {
        if e.none_configured() {
            "no AI provider is configured: add an API key in Settings".into()
        } else {
            e.to_string()
        }
    }

    async fn call_model(&self, run: &GoalRun, task_id: Option<&str>, route: &Route, req: &LlmRequest, on_text: crate::llm::TextSink<'_>) -> Result<LlmTurn, String> {
        let cancel = run.cancel_token();
        let turn = self
            .llm
            .complete(route, req, &|_, _| {}, on_text, &cancel)
            .await
            .map_err(|e| Self::chain_message(&e))?;
        self.account(run, task_id, turn.provider, &turn.model, turn.usage);
        Ok(turn)
    }

    async fn plan(self: &Arc<Self>, run: &Arc<GoalRun>) -> Result<(), String> {
        if !self.ask_budget(run).await {
            return Err("budget limit reached before planning".into());
        }
        let settings = (self.settings)();
        let agents = self.registry.plannable();
        let ids: Vec<&str> = agents.iter().map(|a| a.id).collect();
        let (goal_text, locale, project) = {
            let g = run.goal();
            (prompts::goal_text(&g.text, &g.attachments), g.locale, g.project_root.clone())
        };
        let system = prompts::planner_system(&agents, &self.describe_knowledge(), project.as_deref(), settings.mad.max_tasks, locale);
        let route = self.route_for(&settings, Purpose::Plan, 1);
        let mut req = LlmRequest::new(system, vec![Message::user(goal_text)]);
        req.json = true;
        req.effort = Effort::High;
        req.max_tokens = 8_000;
        let max = settings.mad.max_tasks as usize;

        let first = self.call_model(run, None, &route, &req, &|_| {}).await?;
        let plan = match parse_plan(&first.text(), &ids, max) {
            Ok(p) => p,
            Err(errors) => {
                let errors: Vec<String> = errors.iter().map(ToString::to_string).collect();
                log::info!("mad plan invalid, asking for a repair: {}", errors.len());
                req.messages.push(Message { role: crate::llm::Role::Assistant, parts: first.parts.clone() });
                req.messages.push(Message::user(prompts::repair_prompt(&errors)));
                let second = self.call_model(run, None, &route.prefer(first.provider), &req, &|_| {}).await?;
                parse_plan(&second.text(), &ids, max).map_err(|errs| {
                    format!(
                        "the plan is not valid: {}",
                        errs.iter().map(ToString::to_string).collect::<Vec<_>>().join("; ")
                    )
                })?
            }
        };
        let tasks: Vec<Task> = plan.tasks.into_iter().map(Task::planned).collect();
        {
            let mut g = run.goal();
            g.plan_summary = plan.summary.clone();
            g.tasks = tasks;
            g.updated_at = now_ms();
        }
        let snapshot = run.snapshot();
        (self.emit)(MadEvent::Plan {
            goal_id: snapshot.id.clone(),
            summary: snapshot.plan_summary.clone(),
            tasks: snapshot.tasks.iter().map(light).collect(),
        });
        self.record(
            run,
            AuditKind::Plan,
            None,
            format!(
                "{} tasks: {}",
                snapshot.tasks.len(),
                snapshot.tasks.iter().map(|t| format!("{}={}", t.id, t.agent)).collect::<Vec<_>>().join(", ")
            ),
        );
        self.persist(run);
        Ok(())
    }

    async fn execute_tasks(self: &Arc<Self>, run: &Arc<GoalRun>) {
        let settings = (self.settings)();
        let env = Arc::new(self.env(&settings));
        let cancel = run.cancel_token();
        self.set_state(run, GoalState::Running);
        let concurrency = settings.mad.concurrency.max(1) as usize;
        let mut set: JoinSet<(String, Result<AgentOutput, AgentError>)> = JoinSet::new();
        let mut ids: HashMap<tokio::task::Id, String> = HashMap::new();
        let mut budget_blocked = false;

        loop {
            if !cancel.is_cancelled() && !budget_blocked {
                // Bind first: a guard in the `for` expression would live through the loop.
                let ready = run.goal().ready();
                for id in ready {
                    if set.len() >= concurrency {
                        break;
                    }
                    self.start_task(run, &env, &settings, &id, &mut set, &mut ids);
                }
            }
            if set.is_empty() {
                if budget_blocked && !cancel.is_cancelled() {
                    if self.ask_budget(run).await {
                        budget_blocked = false;
                        continue;
                    }
                    self.cancel_queued(run, "budget limit reached");
                }
                break;
            }
            let Some(joined) = set.join_next_with_id().await else { break };
            match joined {
                Ok((tid, (id, result))) => {
                    ids.remove(&tid);
                    self.handle_result(run, &id, result, &settings, &mut budget_blocked);
                }
                Err(e) => {
                    let id = ids.remove(&e.id()).unwrap_or_default();
                    self.handle_result(run, &id, Err(AgentError::Failed("the agent stopped unexpectedly".into())), &settings, &mut budget_blocked);
                }
            }
        }
    }

    fn cancel_queued(&self, run: &GoalRun, reason: &str) {
        let ids: Vec<String> = {
            let mut g = run.goal();
            let now = now_ms();
            g.tasks
                .iter_mut()
                .filter(|t| t.state == TaskState::Queued)
                .map(|t| {
                    t.state = TaskState::Cancelled;
                    t.ended_at = Some(now);
                    t.error = Some(reason.to_string());
                    t.id.clone()
                })
                .collect()
        };
        for id in ids {
            self.emit_task(run, &id);
        }
    }

    fn start_task(
        self: &Arc<Self>,
        run: &Arc<GoalRun>,
        env: &Arc<AgentEnv>,
        settings: &Settings,
        id: &str,
        set: &mut JoinSet<(String, Result<AgentOutput, AgentError>)>,
        ids: &mut HashMap<tokio::task::Id, String>,
    ) {
        let prepared = {
            let mut g = run.goal();
            let goal_text = prompts::goal_text(&g.text, &g.attachments);
            let (locale, goal_id, autonomy, project) = (g.locale, g.id.clone(), g.autonomy, g.project_root.clone());
            let upstream: Vec<Upstream> = match g.task(id) {
                Some(t) => t
                    .depends_on
                    .iter()
                    .filter_map(|d| g.task(d))
                    .map(|d| Upstream {
                        id: d.id.clone(),
                        agent: d.agent.clone(),
                        title: d.title.clone(),
                        result: d.result.clone().unwrap_or_default(),
                    })
                    .collect(),
                None => return,
            };
            let Some(t) = g.task_mut(id) else { return };
            let agent = self.registry.get(&t.agent);
            let denied = agent.as_ref().and_then(|a| {
                let info = a.info();
                let mut needed = vec![Action::Read, Action::GenerateText];
                if info.writes_artifacts {
                    needed.push(Action::WriteArtifact);
                }
                needed.into_iter().find(|action| decide(autonomy, action, false) != Decision::Allow)
            });
            if let Some(action) = denied {
                t.state = TaskState::Failed;
                t.ended_at = Some(now_ms());
                t.error = Some(format!("not allowed at this autonomy level: {action:?}"));
            }
            match agent.filter(|_| t.state != TaskState::Failed) {
                Some(agent) => {
                    t.state = TaskState::Running;
                    t.attempts += 1;
                    t.started_at = Some(now_ms());
                    t.ended_at = None;
                    let previous_error = t.error.take();
                    let info = agent.info();
                    let mut roots: Vec<PathBuf> = project.iter().map(PathBuf::from).collect();
                    roots.extend(settings.roots());
                    let input = TaskInput {
                        goal_id,
                        goal_text,
                        locale,
                        task_id: t.id.clone(),
                        title: t.title.clone(),
                        instructions: t.instructions.clone(),
                        upstream,
                        previous_error,
                        sandbox: Arc::new(Sandbox::new(roots)),
                        route: self.route_for(settings, info.purpose, t.attempts),
                        max_rounds: settings.mad.max_rounds,
                        web: decide(autonomy, &Action::WebSearch, false) == Decision::Allow,
                        can_ask: autonomy != Autonomy::Advisor,
                    };
                    Some((agent, input))
                }
                None => {
                    if t.state != TaskState::Failed {
                        t.state = TaskState::Failed;
                        t.error = Some(format!("unknown agent '{}'", t.agent));
                    }
                    None
                }
            }
        };
        let Some((agent, input)) = prepared else {
            self.emit_task(run, id);
            self.cascade(run);
            return;
        };
        self.emit_task(run, id);
        let first = input.route.0.first().map(|(p, m)| format!("{} · {m}", p.as_str())).unwrap_or_default();
        self.task_log(run, id, LogKind::Info, &format!("start: {} · {first}", agent.info().id));
        self.record(run, AuditKind::Task, Some(id), format!("start agent={} route={first}", agent.info().id));

        let token = run.cancel_token().child_token();
        run.task_tokens().insert(id.to_string(), token.clone());
        let timeout = Duration::from_secs(settings.mad.task_timeout_secs);
        let brain = self.clone();
        let run2 = run.clone();
        let env2 = env.clone();
        let task_id = id.to_string();
        let handle = set.spawn(async move {
            let hooks = Hooks { brain, run: run2.clone(), task_id: task_id.clone(), cancel: token.clone() };
            let ctx = AgentCtx { env: &env2, input: &input, bank: &run2.bank, hooks: &hooks, cancel: &token };
            let result = match tokio::time::timeout(timeout, agent.run(ctx)).await {
                Ok(r) => r,
                Err(_) => {
                    token.cancel();
                    Err(AgentError::Failed("the task exceeded its time limit".into()))
                }
            };
            (task_id, result)
        });
        ids.insert(handle.id(), id.to_string());
    }

    fn handle_result(&self, run: &GoalRun, id: &str, result: Result<AgentOutput, AgentError>, settings: &Settings, budget_blocked: &mut bool) {
        run.task_tokens().remove(id);
        let now = now_ms();
        match result {
            Ok(out) => {
                let goal_id = run.goal().id.clone();
                for a in &out.artifacts {
                    (self.emit)(MadEvent::Artifact { goal_id: goal_id.clone(), artifact: a.clone() });
                    self.record(run, AuditKind::Artifact, Some(id), format!("artifact {}", a.name));
                }
                {
                    let mut g = run.goal();
                    g.artifacts.extend(out.artifacts.iter().cloned());
                }
                self.update_task(run, id, |t| {
                    t.state = TaskState::Done;
                    t.ended_at = Some(now);
                    t.result = Some(clip(&out.result, MAX_RESULT_CHARS));
                    t.error = None;
                    t.artifacts.extend(out.artifacts.iter().map(|a| a.id.clone()));
                    if let Some(p) = out.provider {
                        t.provider = Some(p);
                        t.model = Some(out.model.clone());
                    }
                });
                self.task_log(run, id, LogKind::Info, "done");
                self.record(run, AuditKind::Task, Some(id), "done");
            }
            Err(AgentError::Cancelled) => {
                self.update_task(run, id, |t| {
                    t.state = TaskState::Cancelled;
                    t.ended_at = Some(now);
                    t.error = Some("cancelled".into());
                });
                self.record(run, AuditKind::Task, Some(id), "cancelled");
                self.cascade(run);
            }
            Err(AgentError::Budget(message)) => {
                *budget_blocked = true;
                self.update_task(run, id, |t| {
                    t.state = TaskState::Queued;
                    t.attempts = t.attempts.saturating_sub(1);
                });
                self.task_log(run, id, LogKind::Warn, &format!("paused: {message}"));
            }
            Err(AgentError::Failed(message)) => {
                let attempts = run.goal().task(id).map(|t| t.attempts).unwrap_or(0);
                let retry = attempts <= settings.mad.max_retries;
                self.task_log(run, id, LogKind::Error, &message);
                self.update_task(run, id, |t| {
                    t.error = Some(message.clone());
                    if retry {
                        t.state = TaskState::Queued;
                    } else {
                        t.state = TaskState::Failed;
                        t.ended_at = Some(now);
                    }
                });
                if retry {
                    self.task_log(run, id, LogKind::Warn, "retrying on the next provider");
                } else {
                    self.cascade(run);
                }
                self.record(run, AuditKind::Task, Some(id), if retry { "failed, retrying" } else { "failed" });
            }
        }
        self.persist(run);
    }

    async fn finish(self: &Arc<Self>, run: &Arc<GoalRun>) -> Result<(), String> {
        let settings = (self.settings)();
        let snapshot = run.snapshot();
        let done: Vec<&Task> = snapshot.tasks.iter().filter(|t| t.kind == TaskKind::Planned && t.state == TaskState::Done).collect();
        if done.is_empty() {
            let reasons: Vec<String> = snapshot
                .tasks
                .iter()
                .filter_map(|t| t.error.as_ref().map(|e| format!("{}: {e}", t.id)))
                .collect();
            return Err(format!("no task finished ({})", reasons.join("; ")));
        }

        let evidence = run.bank.all();
        let artifact_names: Vec<String> = snapshot.artifacts.iter().map(|a| a.name.clone()).collect();
        let affordable = self.ask_budget(run).await;
        let answer = if affordable {
            self.synthesize(run, &settings, &snapshot, &evidence, &artifact_names).await?
        } else {
            // No budget left: deliver the agents' results as they are.
            done.iter()
                .map(|t| format!("## {}\n\n{}", t.title, t.result.clone().unwrap_or_default()))
                .collect::<Vec<_>>()
                .join("\n\n")
        };
        {
            let mut g = run.goal();
            g.answer = Some(answer.clone());
            g.evidence = evidence.clone();
        }
        let goal_id = snapshot.id.clone();
        match self.artifacts.write_text(&goal_id, "synthesis", &format!("respuesta {}", snapshot.title), ArtifactKind::Markdown, &answer) {
            Ok(a) => {
                run.goal().artifacts.push(a.clone());
                (self.emit)(MadEvent::Artifact { goal_id: goal_id.clone(), artifact: a });
            }
            Err(e) => log::warn!("answer artifact not saved: {e}"),
        }

        let cited = cited_ids(&answer);
        if affordable && settings.mad.verify && !cited.is_empty() && !evidence.is_empty() && self.ask_budget(run).await {
            self.verify(run, &settings, &answer, &evidence, &cited).await;
        }

        self.set_state(run, GoalState::Done);
        self.record(run, AuditKind::Goal, None, format!("done; evidence={} cited={}", evidence.len(), cited.len()));
        self.emit_done(run);
        log::info!("mad goal done: id={goal_id}");
        // The knowledge grows: index MAD's own results.
        let brain = self.clone();
        spawn(async move {
            brain.index_artifacts().await;
        });
        Ok(())
    }

    fn add_system_task(&self, run: &GoalRun, id: &str, agent: &str, title: &str, kind: TaskKind) {
        {
            let mut g = run.goal();
            let deps: Vec<String> = g.tasks.iter().filter(|t| t.kind == TaskKind::Planned).map(|t| t.id.clone()).collect();
            g.tasks.retain(|t| t.id != id);
            let mut t = Task::new(id.into(), agent.into(), title.into(), String::new(), deps, kind);
            t.state = TaskState::Running;
            t.attempts = 1;
            t.started_at = Some(now_ms());
            g.tasks.push(t);
        }
        self.emit_task(run, id);
    }

    async fn synthesize(&self, run: &GoalRun, settings: &Settings, goal: &Goal, evidence: &[Evidence], artifacts: &[String]) -> Result<String, String> {
        self.set_state(run, GoalState::Synthesizing);
        let title = if goal.locale == crate::settings::Locale::En { "Final answer" } else { "Respuesta final" };
        self.add_system_task(run, "synthesis", "mad", title, TaskKind::Synthesis);
        let planned: Vec<Task> = goal.tasks.iter().filter(|t| t.kind == TaskKind::Planned).cloned().collect();
        let mut req = LlmRequest::new(
            prompts::synthesis_system(goal.locale),
            vec![Message::user(prompts::synthesis_user(
                &prompts::goal_text(&goal.text, &goal.attachments),
                &goal.plan_summary,
                &planned,
                evidence,
                artifacts,
            ))],
        );
        req.effort = Effort::High;
        req.max_tokens = 16_000;
        let route = self.route_for(settings, Purpose::Plan, 1);
        let goal_id = goal.id.clone();
        let on_text = |t: &str| (self.emit)(MadEvent::AnswerDelta { goal_id: goal_id.clone(), text: t.to_string() });
        match self.call_model(run, Some("synthesis"), &route, &req, &on_text).await {
            Ok(turn) => {
                let answer = turn.text().trim().to_string();
                self.update_task(run, "synthesis", |t| {
                    t.state = TaskState::Done;
                    t.ended_at = Some(now_ms());
                    t.result = Some(clip(&answer, MAX_RESULT_CHARS));
                });
                if answer.is_empty() {
                    return Err("the final answer came back empty".into());
                }
                Ok(answer)
            }
            Err(e) => {
                self.update_task(run, "synthesis", |t| {
                    t.state = TaskState::Failed;
                    t.ended_at = Some(now_ms());
                    t.error = Some(e.clone());
                });
                Err(e)
            }
        }
    }

    async fn verify(&self, run: &GoalRun, settings: &Settings, answer: &str, evidence: &[Evidence], cited: &[String]) {
        self.set_state(run, GoalState::Verifying);
        let locale = run.goal().locale;
        let title = if locale == crate::settings::Locale::En { "Verify against the evidence" } else { "Verificar contra la evidencia" };
        self.add_system_task(run, "verification", "verifier", title, TaskKind::Verification);
        // Cited excerpts first, then the rest, up to a bound.
        let mut ordered: Vec<Evidence> = evidence.iter().filter(|e| cited.contains(&e.id)).cloned().collect();
        ordered.extend(evidence.iter().filter(|e| !cited.contains(&e.id)).take(10).cloned());
        ordered.truncate(40);
        let mut req = LlmRequest::new(prompts::verifier_system(locale), vec![Message::user(prompts::verifier_user(answer, &ordered))]);
        req.json = true;
        req.effort = Effort::Medium;
        req.max_tokens = 6_000;
        let route = self.route_for(settings, Purpose::Plan, 1);
        let outcome = self.call_model(run, Some("verification"), &route, &req, &|_| {}).await;
        let parsed = outcome.as_ref().ok().and_then(|t| prompts::parse_verification(&t.text(), evidence));
        match (outcome, parsed) {
            (Ok(_), Some(v)) => {
                let line = format!("supported={} unsupported={} contradicted={}", v.supported, v.unsupported, v.contradicted);
                self.update_task(run, "verification", |t| {
                    t.state = TaskState::Done;
                    t.ended_at = Some(now_ms());
                    t.result = Some(v.summary.clone());
                });
                self.task_log(run, "verification", LogKind::Info, &line);
                run.goal().verification = Some(v);
            }
            (Ok(_), None) => {
                self.update_task(run, "verification", |t| {
                    t.state = TaskState::Failed;
                    t.ended_at = Some(now_ms());
                    t.error = Some("the verifier's answer was not valid JSON".into());
                });
            }
            (Err(e), _) => {
                self.update_task(run, "verification", |t| {
                    t.state = TaskState::Failed;
                    t.ended_at = Some(now_ms());
                    t.error = Some(e);
                });
            }
        }
    }

    // ---- knowledge base -----------------------------------------------------------------

    pub fn knowledge(&self) -> Vec<CollectionInfo> {
        self.kb.list()
    }

    fn emit_kb(&self) {
        (self.emit)(MadEvent::Kb { collections: self.kb.list() });
    }

    async fn index_artifacts(&self) {
        let settings = (self.settings)();
        let root = self.artifacts.root().to_path_buf();
        if std::fs::create_dir_all(&root).is_err() {
            return;
        }
        let embed = self.embed_config(&settings);
        let name = if settings.locale == crate::settings::Locale::En { "MAD results" } else { "Resultados de MAD" };
        let emit = self.emit.clone();
        let on_progress = move |p: &super::rag::Progress| emit(MadEvent::KbProgress { progress: p.clone() });
        let _guard = self.kb_sync.lock().await;
        if let Err(e) = self.kb.index(ARTIFACTS_COLLECTION, name, CollectionKind::Artifacts, &root, embed, &on_progress).await {
            log::warn!("artifacts index failed: {e}");
        }
        self.emit_kb();
    }

    /// Mirrors the project folders of Settings: indexes new ones (incrementally when
    /// `force`), removes collections of folders that were removed.
    pub async fn sync_knowledge(&self, force: bool) {
        let settings = (self.settings)();
        let embed = self.embed_config(&settings);
        let wants_semantic = embed.is_some();
        let roots: Vec<(String, PathBuf)> = settings
            .roots()
            .into_iter()
            .filter_map(|r| r.canonicalize().ok().filter(|c| c.is_dir()))
            .map(|c| (project_collection_id(&c), c))
            .collect();
        {
            let _guard = self.kb_sync.lock().await;
            for c in self.kb.list() {
                if c.kind == CollectionKind::Project
                    && !roots.iter().any(|(id, _)| *id == c.id)
                    && let Err(e) = self.kb.remove(&c.id)
                {
                    log::warn!("kb collection not removed: {e}");
                }
            }
            let existing = self.kb.list();
            for (id, root) in &roots {
                let current = existing.iter().find(|c| c.id == *id);
                let stale = current.is_none_or(|c| c.semantic != wants_semantic);
                if !(force || stale) {
                    continue;
                }
                let name = root.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_else(|| id.clone());
                let emit = self.emit.clone();
                let on_progress = move |p: &super::rag::Progress| emit(MadEvent::KbProgress { progress: p.clone() });
                if let Err(e) = self.kb.index(id, &name, CollectionKind::Project, root, embed.clone(), &on_progress).await {
                    log::warn!("kb index failed: id={id} error={e}");
                }
                self.emit_kb();
            }
        }
        let has_artifacts = self.kb.list().iter().any(|c| c.id == ARTIFACTS_COLLECTION);
        if force || !has_artifacts || self.kb.list().iter().any(|c| c.id == ARTIFACTS_COLLECTION && c.semantic != wants_semantic) {
            self.index_artifacts().await;
        }
        self.emit_kb();
    }

    pub fn remove_collection(&self, id: &str) -> AppResult<()> {
        self.kb.remove(id)?;
        self.emit_kb();
        Ok(())
    }

    pub async fn search_knowledge(&self, query: &str, k: usize) -> Vec<super::rag::Hit> {
        let settings = (self.settings)();
        let embed = self.embed_config(&settings);
        let rerank = self.rerank_config(&settings);
        self.kb
            .search(query, &super::rag::SearchOptions { k, collections: None }, embed.as_ref(), rerank.as_ref(), &CancellationToken::new())
            .await
    }
}

struct Hooks {
    brain: Arc<Brain>,
    run: Arc<GoalRun>,
    task_id: String,
    cancel: CancellationToken,
}

impl TaskHooks for Hooks {
    fn log(&self, kind: LogKind, text: &str) {
        self.brain.task_log(&self.run, &self.task_id, kind, text);
    }

    fn dialog_event(&self, event: &DialogEvent) {
        match event {
            DialogEvent::Attempt { provider, model } => {
                self.brain.task_log(&self.run, &self.task_id, LogKind::Info, &format!("model: {} · {model}", provider.as_str()));
            }
            DialogEvent::ToolStart { detail, .. } => {
                self.brain.task_log(&self.run, &self.task_id, LogKind::Tool, detail);
                self.brain.record(&self.run, AuditKind::Tool, Some(&self.task_id), detail.clone());
            }
            DialogEvent::ToolEnd { name, ok: false, .. } => {
                self.brain.task_log(&self.run, &self.task_id, LogKind::Warn, &format!("{name} returned an error"));
            }
            DialogEvent::ToolEnd { .. } => {}
            DialogEvent::Turn { provider, model, usage } => {
                self.brain.account(&self.run, Some(&self.task_id), *provider, model, *usage);
            }
        }
    }

    fn evidence(&self, fresh: &[Evidence], cited: &[Evidence]) {
        let goal_id = {
            let mut g = self.run.goal();
            g.evidence.extend(fresh.iter().cloned());
            if let Some(t) = g.task_mut(&self.task_id) {
                for e in cited {
                    if !t.evidence.contains(&e.id) {
                        t.evidence.push(e.id.clone());
                    }
                }
            }
            g.id.clone()
        };
        if !fresh.is_empty() {
            (self.brain.emit)(MadEvent::Evidence { goal_id, items: fresh.to_vec() });
            self.brain.record(&self.run, AuditKind::Knowledge, Some(&self.task_id), format!("{} new excerpts", fresh.len()));
        }
    }

    fn ask_user<'a>(&'a self, question: &'a str) -> BoxFuture<'a, Option<String>> {
        Box::pin(async move {
            let brain = &self.brain;
            let goal_id = self.run.goal().id.clone();
            let id = format!("q-{}", uuid::Uuid::new_v4().simple());
            let view = QuestionView {
                id: id.clone(),
                goal_id: goal_id.clone(),
                task_id: self.task_id.clone(),
                text: question.to_string(),
                created_at: now_ms(),
            };
            let rx = brain.questions.open(&id, &goal_id, view.clone());
            brain.update_task(&self.run, &self.task_id, |t| t.state = TaskState::WaitingUser);
            (brain.emit)(MadEvent::Question { question: view });
            brain.record(&self.run, AuditKind::Approval, Some(&self.task_id), "question to the user");
            let answer = tokio::select! {
                a = rx => a.ok(),
                _ = self.cancel.cancelled() => None,
            };
            if brain.questions.close(&id) {
                (brain.emit)(MadEvent::QuestionClosed { id });
            }
            brain.update_task(&self.run, &self.task_id, |t| {
                if t.state == TaskState::WaitingUser {
                    t.state = TaskState::Running;
                }
            });
            answer
        })
    }

    fn guard(&self) -> Result<(), String> {
        match self.brain.limit(&self.run) {
            None => Ok(()),
            Some(Limit::Goal { spent, budget }) => Err(format!("goal budget reached (${spent:.2} of ${budget:.2})")),
            Some(Limit::Daily { spent, budget }) => Err(format!("daily budget reached (${spent:.2} of ${budget:.2})")),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::llm::testing::{FakeProvider, secrets_with, text_turn, tool_turn};
    use crate::llm::{LlmRequest, Part, ProviderError, Role};
    use crate::mad::rag::store::CollectionKind;
    use serde_json::json;
    use std::sync::Mutex as StdMutex;
    use tokio::sync::mpsc;

    fn last_has_tool_result(req: &LlmRequest) -> bool {
        req.messages
            .last()
            .is_some_and(|m| m.role == Role::User && m.parts.iter().any(|p| matches!(p, Part::ToolResult { .. })))
    }

    fn scripted() -> Arc<FakeProvider> {
        FakeProvider::new(
            ProviderId::Nvidia,
            Box::new(|req: &LlmRequest| {
                let s = req.system.as_str();
                if s.contains("planner of MAD") {
                    return Ok(text_turn(
                        r#"{"summary":"Buscar y combinar","tasks":[
                          {"id":"r1","agent":"retriever","title":"Aprobaciones","instructions":"Busca cómo se aprueban permisos"},
                          {"id":"r2","agent":"retriever","title":"Personaje","instructions":"Busca cómo es la esfera"},
                          {"id":"a1","agent":"analyst","title":"Combinar","instructions":"Combina","dependsOn":["r1","r2"]}]}"#,
                    ));
                }
                if s.contains("Retriever agent") {
                    if last_has_tool_result(req) {
                        return Ok(text_turn("- Hallazgo [S1]"));
                    }
                    return Ok(tool_turn("c1", "kb_search", json!({"query": "permisos aprobaciones"})));
                }
                if s.contains("Analyst agent") {
                    return Ok(text_turn("Análisis: aprobaciones con Permitir/Denegar [S1]."));
                }
                if s.contains("orchestrator of a multi-agent RAG") {
                    return Ok(text_turn("MADI aprueba permisos con Permitir, Denegar o Siempre [S1]."));
                }
                if s.contains("Verifier of MAD") {
                    return Ok(text_turn(r#"{"claims":[{"claim":"MADI aprueba permisos","status":"supported","sources":["S1"]}],"summary":"Respaldado."}"#));
                }
                Err(ProviderError::BadResponse(format!("unexpected prompt: {}", &s[..40.min(s.len())])))
            }),
        )
    }

    struct Fixture {
        brain: Arc<Brain>,
        rx: mpsc::UnboundedReceiver<MadEvent>,
        _dirs: (tempfile::TempDir, tempfile::TempDir),
    }

    async fn fixture(provider: Arc<FakeProvider>, tweak: impl Fn(&mut Settings)) -> Fixture {
        let data = tempfile::tempdir().unwrap();
        let project = tempfile::tempdir().unwrap();
        std::fs::write(project.path().join("aprobaciones.md"), "# Aprobaciones\nMADI aprueba permisos con Permitir, Denegar o Siempre.\n").unwrap();
        std::fs::write(project.path().join("personaje.md"), "# Personaje\nLa esfera cambia de color.\n").unwrap();
        let llm = Arc::new(LlmChain::with_providers(secrets_with(&[SecretKey::NvidiaApiKey]), vec![provider]));
        let mut settings = Settings {
            project_roots: vec![project.path().to_string_lossy().into_owned()],
            ..Settings::default()
        };
        tweak(&mut settings);
        let shared = Arc::new(StdMutex::new(settings));
        let source: SettingsSource = {
            let shared = shared.clone();
            Arc::new(move || shared.lock().unwrap().clone())
        };
        let (tx, rx) = mpsc::unbounded_channel();
        let emit: Emitter = Arc::new(move |e| {
            let _ = tx.send(e);
        });
        let brain = Brain::new(data.path(), llm, source, emit);
        brain.sync_knowledge(false).await;
        assert!(brain.knowledge().iter().any(|c| c.kind == CollectionKind::Project && c.files == 2));
        Fixture { brain, rx, _dirs: (data, project) }
    }

    async fn wait_done(rx: &mut mpsc::UnboundedReceiver<MadEvent>) -> Vec<MadEvent> {
        let mut seen = Vec::new();
        let deadline = tokio::time::Instant::now() + Duration::from_secs(10);
        loop {
            let e = tokio::time::timeout_at(deadline, rx.recv()).await.expect("timed out").expect("closed");
            let done = matches!(e, MadEvent::Done { .. });
            seen.push(e);
            if done {
                return seen;
            }
        }
    }

    #[tokio::test]
    async fn runs_a_multi_agent_rag_goal_end_to_end() {
        let mut f = fixture(scripted(), |_| {}).await;
        let id = f.brain.submit(SubmitRequest { text: "¿Cómo aprueba permisos MADI?".into(), ..Default::default() }).unwrap();
        let events = wait_done(&mut f.rx).await;
        let goal = f.brain.goal(&id).unwrap();
        assert_eq!(goal.state, GoalState::Done, "error: {:?}", goal.error);
        assert!(goal.answer.as_deref().unwrap().contains("[S1]"));
        assert_eq!(goal.evidence[0].source, "aprobaciones.md");
        let planned: Vec<_> = goal.tasks.iter().filter(|t| t.kind == TaskKind::Planned).collect();
        assert!(planned.iter().all(|t| t.state == TaskState::Done));
        assert!(goal.tasks.iter().any(|t| t.kind == TaskKind::Synthesis && t.state == TaskState::Done));
        let v = goal.verification.clone().unwrap();
        assert_eq!(v.supported, 1);
        assert!(events.iter().any(|e| matches!(e, MadEvent::Plan { tasks, .. } if tasks.len() == 3)));
        assert!(events.iter().any(|e| matches!(e, MadEvent::Evidence { .. })));
        assert!(events.iter().any(|e| matches!(e, MadEvent::AnswerDelta { .. })));
        // The analyst saw the retrievers' results.
        let a1 = goal.task("a1").unwrap();
        assert!(a1.started_at >= goal.task("r1").unwrap().ended_at);
        assert!(f.brain.audit(&id).unwrap().iter().any(|e| e.kind == AuditKind::Plan));
        // Persisted: a fresh brain sees the finished goal.
        assert_eq!(f.brain.goals()[0].state, GoalState::Done);
    }

    #[tokio::test]
    async fn advisor_only_plans_until_executed() {
        let mut f = fixture(scripted(), |s| s.mad.autonomy = Autonomy::Advisor).await;
        let id = f.brain.submit(SubmitRequest { text: "Documenta".into(), ..Default::default() }).unwrap();
        let deadline = tokio::time::Instant::now() + Duration::from_secs(10);
        loop {
            let e = tokio::time::timeout_at(deadline, f.rx.recv()).await.unwrap().unwrap();
            if matches!(&e, MadEvent::Goal { goal } if goal.state == GoalState::Proposed) {
                break;
            }
        }
        let g = f.brain.goal(&id).unwrap();
        assert!(g.tasks.iter().all(|t| t.state == TaskState::Queued));
        f.brain.execute(&id).unwrap();
        wait_done(&mut f.rx).await;
        assert_eq!(f.brain.goal(&id).unwrap().state, GoalState::Done);
    }

    #[tokio::test]
    async fn invalid_plans_are_never_executed() {
        let provider = FakeProvider::new(ProviderId::Nvidia, Box::new(|_| Ok(text_turn(r#"{"tasks":[{"id":"x","agent":"hacker","title":"rm -rf"}]}"#))));
        let mut f = fixture(provider.clone(), |_| {}).await;
        let id = f.brain.submit(SubmitRequest { text: "x".into(), ..Default::default() }).unwrap();
        wait_done(&mut f.rx).await;
        let g = f.brain.goal(&id).unwrap();
        assert_eq!(g.state, GoalState::Failed);
        assert!(g.error.unwrap().contains("not valid"));
        assert!(g.tasks.is_empty());
        assert_eq!(provider.calls(), 2, "one plan and one repair attempt");
    }

    #[tokio::test]
    async fn failed_tasks_retry_then_cascade_and_goal_still_answers() {
        let provider = FakeProvider::new(
            ProviderId::Nvidia,
            Box::new(|req: &LlmRequest| {
                let s = req.system.as_str();
                if s.contains("planner of MAD") {
                    return Ok(text_turn(
                        r#"{"tasks":[{"id":"r1","agent":"retriever","title":"A"},{"id":"r2","agent":"research","title":"B"},{"id":"a1","agent":"analyst","title":"C","dependsOn":["r2"]}]}"#,
                    ));
                }
                if s.contains("Research agent") {
                    return Err(ProviderError::Server(500));
                }
                if s.contains("Retriever agent") {
                    return Ok(text_turn("Nada relevante."));
                }
                Ok(text_turn("Respuesta parcial."))
            }),
        );
        let mut f = fixture(provider, |s| s.mad.max_retries = 1).await;
        let id = f.brain.submit(SubmitRequest { text: "x".into(), ..Default::default() }).unwrap();
        wait_done(&mut f.rx).await;
        let g = f.brain.goal(&id).unwrap();
        assert_eq!(g.state, GoalState::Done);
        let r2 = g.task("r2").unwrap();
        assert_eq!(r2.state, TaskState::Failed);
        assert_eq!(r2.attempts, 2);
        assert_eq!(g.task("a1").unwrap().state, TaskState::Cancelled);
        assert_eq!(g.task("r1").unwrap().state, TaskState::Done);
        assert!(g.verification.is_none(), "nothing cited, nothing to verify");
    }

    #[tokio::test]
    async fn cancelling_stops_everything() {
        let provider = FakeProvider::new(
            ProviderId::Nvidia,
            Box::new(|req: &LlmRequest| {
                if req.system.contains("planner of MAD") {
                    return Ok(text_turn(r#"{"tasks":[{"id":"r1","agent":"research","title":"A"}]}"#));
                }
                // The research agent keeps asking the user and waits.
                Ok(tool_turn("q", "ask_user", json!({"question": "¿Qué carpeta?"})))
            }),
        );
        let mut f = fixture(provider, |_| {}).await;
        let id = f.brain.submit(SubmitRequest { text: "x".into(), ..Default::default() }).unwrap();
        let deadline = tokio::time::Instant::now() + Duration::from_secs(10);
        loop {
            let e = tokio::time::timeout_at(deadline, f.rx.recv()).await.unwrap().unwrap();
            if matches!(e, MadEvent::Question { .. }) {
                break;
            }
        }
        assert_eq!(f.brain.pending().1.len(), 1);
        f.brain.cancel_goal(&id).unwrap();
        wait_done(&mut f.rx).await;
        let g = f.brain.goal(&id).unwrap();
        assert_eq!(g.state, GoalState::Cancelled);
        assert!(g.tasks.iter().all(|t| t.state == TaskState::Cancelled));
        assert!(f.brain.pending().1.is_empty());
        f.brain.delete_goal(&id).unwrap();
        assert!(f.brain.goal(&id).is_err());
    }

    #[tokio::test]
    async fn validates_submissions() {
        let f = fixture(scripted(), |_| {}).await;
        assert!(f.brain.submit(SubmitRequest { text: "   ".into(), ..Default::default() }).is_err());
        let too_many = vec![Attachment { name: "a".into(), text: "b".into() }; 6];
        assert!(f.brain.submit(SubmitRequest { text: "x".into(), attachments: too_many, ..Default::default() }).is_err());
    }
}
