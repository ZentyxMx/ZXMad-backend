//! A goal and its tasks: the state MAD persists and shows. Pure data plus the scheduling
//! queries the orchestrator needs (ready tasks, cascades), all unit-tested.

use serde::{Deserialize, Serialize};

use super::plan::PlannedTask;
use super::settings::Autonomy;
use crate::llm::{ProviderId, Usage};
use crate::settings::Locale;

pub const MAX_LOG_LINES: usize = 200;
pub const MAX_LOG_CHARS: usize = 500;
pub const MAX_RESULT_CHARS: usize = 40_000;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub enum GoalState {
    Planning,
    /// Advisor level: the plan waits for the user.
    Proposed,
    Running,
    /// Waiting for a decision (budget, approval).
    Paused,
    Synthesizing,
    Verifying,
    Done,
    Failed,
    Cancelled,
}

impl GoalState {
    pub fn is_active(self) -> bool {
        matches!(self, Self::Planning | Self::Running | Self::Paused | Self::Synthesizing | Self::Verifying)
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub enum TaskState {
    Queued,
    Running,
    WaitingApproval,
    WaitingUser,
    Done,
    Failed,
    Cancelled,
}

impl TaskState {
    pub fn is_terminal(self) -> bool {
        matches!(self, Self::Done | Self::Failed | Self::Cancelled)
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub enum TaskKind {
    Planned,
    Synthesis,
    Verification,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub enum LogKind {
    Info,
    Tool,
    Warn,
    Error,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct LogLine {
    pub at: u64,
    pub kind: LogKind,
    pub text: String,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Task {
    pub id: String,
    pub agent: String,
    pub title: String,
    pub instructions: String,
    pub depends_on: Vec<String>,
    pub kind: TaskKind,
    pub state: TaskState,
    pub attempts: u32,
    pub provider: Option<ProviderId>,
    pub model: Option<String>,
    pub started_at: Option<u64>,
    pub ended_at: Option<u64>,
    pub cost_usd: f64,
    pub usage: Usage,
    pub result: Option<String>,
    pub error: Option<String>,
    pub artifacts: Vec<String>,
    pub evidence: Vec<String>,
    pub log: Vec<LogLine>,
}

impl Task {
    pub fn planned(p: PlannedTask) -> Self {
        Self::new(p.id, p.agent, p.title, p.instructions, p.depends_on, TaskKind::Planned)
    }

    pub fn new(
        id: String,
        agent: String,
        title: String,
        instructions: String,
        depends_on: Vec<String>,
        kind: TaskKind,
    ) -> Self {
        Self {
            id,
            agent,
            title,
            instructions,
            depends_on,
            kind,
            state: TaskState::Queued,
            attempts: 0,
            provider: None,
            model: None,
            started_at: None,
            ended_at: None,
            cost_usd: 0.0,
            usage: Usage::default(),
            result: None,
            error: None,
            artifacts: Vec::new(),
            evidence: Vec::new(),
            log: Vec::new(),
        }
    }

    pub fn push_log(&mut self, line: LogLine) -> LogLine {
        let mut line = line;
        if line.text.chars().count() > MAX_LOG_CHARS {
            line.text = line.text.chars().take(MAX_LOG_CHARS - 1).collect::<String>() + "…";
        }
        if self.log.len() >= MAX_LOG_LINES {
            self.log.remove(0);
        }
        self.log.push(line.clone());
        line
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Attachment {
    pub name: String,
    pub text: String,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Evidence {
    /// `S1`, `S2`… stable within the goal.
    pub id: String,
    pub collection: String,
    pub collection_name: String,
    pub source: String,
    pub start_line: u32,
    pub end_line: u32,
    pub heading: Option<String>,
    pub excerpt: String,
    pub task_id: String,
    /// Absolute folder of the collection, to open the file.
    pub root: String,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub enum ClaimStatus {
    Supported,
    Unsupported,
    Contradicted,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ClaimCheck {
    pub claim: String,
    pub status: ClaimStatus,
    pub sources: Vec<String>,
    pub note: String,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Verification {
    pub supported: u32,
    pub unsupported: u32,
    pub contradicted: u32,
    pub claims: Vec<ClaimCheck>,
    pub summary: String,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub enum ArtifactKind {
    Markdown,
    Text,
    Json,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Artifact {
    pub id: String,
    pub task_id: String,
    pub name: String,
    pub kind: ArtifactKind,
    pub size: u64,
    pub path: String,
    pub created_at: u64,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Goal {
    pub id: String,
    pub title: String,
    pub text: String,
    pub attachments: Vec<Attachment>,
    pub project_root: Option<String>,
    pub autonomy: Autonomy,
    pub budget_usd: f64,
    /// The user allowed this goal to go over the daily budget.
    pub allow_over_daily: bool,
    pub locale: Locale,
    pub state: GoalState,
    pub created_at: u64,
    pub updated_at: u64,
    pub plan_summary: String,
    pub tasks: Vec<Task>,
    pub answer: Option<String>,
    pub verification: Option<Verification>,
    pub evidence: Vec<Evidence>,
    pub artifacts: Vec<Artifact>,
    pub spent_usd: f64,
    pub usage: Usage,
    pub error: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct GoalSummary {
    pub id: String,
    pub title: String,
    pub state: GoalState,
    pub autonomy: Autonomy,
    pub created_at: u64,
    pub updated_at: u64,
    pub spent_usd: f64,
    pub budget_usd: f64,
    pub tasks: u32,
    pub done: u32,
    pub failed: u32,
    pub error: Option<String>,
}

pub fn title_from(text: &str) -> String {
    let first = text.lines().map(str::trim).find(|l| !l.is_empty()).unwrap_or("");
    let mut t: String = first.chars().take(80).collect();
    if first.chars().count() > 80 {
        t.push('…');
    }
    t
}

impl Goal {
    pub fn summary(&self) -> GoalSummary {
        let planned = || self.tasks.iter().filter(|t| t.kind == TaskKind::Planned);
        GoalSummary {
            id: self.id.clone(),
            title: self.title.clone(),
            state: self.state,
            autonomy: self.autonomy,
            created_at: self.created_at,
            updated_at: self.updated_at,
            spent_usd: self.spent_usd,
            budget_usd: self.budget_usd,
            tasks: planned().count() as u32,
            done: planned().filter(|t| t.state == TaskState::Done).count() as u32,
            failed: planned().filter(|t| t.state == TaskState::Failed).count() as u32,
            error: self.error.clone(),
        }
    }

    pub fn task(&self, id: &str) -> Option<&Task> {
        self.tasks.iter().find(|t| t.id == id)
    }

    pub fn task_mut(&mut self, id: &str) -> Option<&mut Task> {
        self.tasks.iter_mut().find(|t| t.id == id)
    }

    /// Queued planned tasks whose dependencies are all done.
    pub fn ready(&self) -> Vec<String> {
        self.tasks
            .iter()
            .filter(|t| t.kind == TaskKind::Planned && t.state == TaskState::Queued)
            .filter(|t| {
                t.depends_on
                    .iter()
                    .all(|d| self.task(d).is_some_and(|dep| dep.state == TaskState::Done))
            })
            .map(|t| t.id.clone())
            .collect()
    }

    /// Cancels queued tasks that depend (directly or not) on a failed or cancelled task.
    /// Returns the ids that changed.
    pub fn cascade_blocked(&mut self, now: u64) -> Vec<String> {
        let mut changed = Vec::new();
        loop {
            let blocked: Vec<String> = self
                .tasks
                .iter()
                .filter(|t| t.kind == TaskKind::Planned && t.state == TaskState::Queued)
                .filter(|t| {
                    t.depends_on.iter().any(|d| {
                        self.task(d)
                            .is_some_and(|dep| matches!(dep.state, TaskState::Failed | TaskState::Cancelled))
                    })
                })
                .map(|t| t.id.clone())
                .collect();
            if blocked.is_empty() {
                break;
            }
            for id in blocked {
                if let Some(t) = self.task_mut(&id) {
                    t.state = TaskState::Cancelled;
                    t.ended_at = Some(now);
                    t.error = Some("a task it depends on did not finish".into());
                    changed.push(id);
                }
            }
        }
        changed
    }

    pub fn planned_terminal(&self) -> bool {
        self.tasks
            .iter()
            .filter(|t| t.kind == TaskKind::Planned)
            .all(|t| t.state.is_terminal())
    }

    /// Resets a failed or cancelled task and the tasks cancelled because of it.
    pub fn reset_for_retry(&mut self, id: &str) -> Vec<String> {
        let mut reset = Vec::new();
        let mut frontier = vec![id.to_string()];
        while let Some(current) = frontier.pop() {
            let dependents: Vec<String> = self
                .tasks
                .iter()
                .filter(|t| t.depends_on.contains(&current) && t.state == TaskState::Cancelled)
                .map(|t| t.id.clone())
                .collect();
            if let Some(t) = self.task_mut(&current)
                && matches!(t.state, TaskState::Failed | TaskState::Cancelled)
            {
                t.state = TaskState::Queued;
                t.error = None;
                t.ended_at = None;
                t.attempts = 0;
                reset.push(current.clone());
                frontier.extend(dependents);
            }
        }
        reset
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    pub fn goal_with(tasks: &[(&str, &[&str])]) -> Goal {
        Goal {
            id: "g1".into(),
            title: "t".into(),
            text: "t".into(),
            attachments: vec![],
            project_root: None,
            autonomy: Autonomy::Assistant,
            budget_usd: 1.0,
            allow_over_daily: false,
            locale: Locale::Es,
            state: GoalState::Running,
            created_at: 0,
            updated_at: 0,
            plan_summary: String::new(),
            tasks: tasks
                .iter()
                .map(|(id, deps)| {
                    Task::new(
                        id.to_string(),
                        "docs".into(),
                        id.to_string(),
                        String::new(),
                        deps.iter().map(|d| d.to_string()).collect(),
                        TaskKind::Planned,
                    )
                })
                .collect(),
            answer: None,
            verification: None,
            evidence: vec![],
            artifacts: vec![],
            spent_usd: 0.0,
            usage: Usage::default(),
            error: None,
        }
    }

    #[test]
    fn ready_respects_dependencies() {
        let mut g = goal_with(&[("a", &[]), ("b", &[]), ("c", &["a", "b"])]);
        assert_eq!(g.ready(), vec!["a", "b"]);
        g.task_mut("a").unwrap().state = TaskState::Done;
        assert_eq!(g.ready(), vec!["b"]);
        g.task_mut("b").unwrap().state = TaskState::Done;
        assert_eq!(g.ready(), vec!["c"]);
    }

    #[test]
    fn failures_cascade_and_retry_restores() {
        let mut g = goal_with(&[("a", &[]), ("b", &["a"]), ("c", &["b"]), ("d", &[])]);
        g.task_mut("a").unwrap().state = TaskState::Failed;
        assert_eq!(g.cascade_blocked(5), vec!["b", "c"]);
        assert_eq!(g.task("d").unwrap().state, TaskState::Queued);
        g.task_mut("d").unwrap().state = TaskState::Done;
        assert!(g.planned_terminal());
        let reset = g.reset_for_retry("a");
        assert_eq!(reset, vec!["a", "b", "c"]);
        assert_eq!(g.ready(), vec!["a"]);
        let s = g.summary();
        assert_eq!((s.tasks, s.done, s.failed), (4, 1, 0));
    }

    #[test]
    fn logs_are_bounded() {
        let mut t = Task::new("a".into(), "docs".into(), "a".into(), String::new(), vec![], TaskKind::Planned);
        for i in 0..(MAX_LOG_LINES + 10) {
            t.push_log(LogLine { at: i as u64, kind: LogKind::Info, text: "x".repeat(MAX_LOG_CHARS + 5) });
        }
        assert_eq!(t.log.len(), MAX_LOG_LINES);
        assert_eq!(t.log[0].at, 10);
        assert_eq!(t.log[0].text.chars().count(), MAX_LOG_CHARS);
    }

    #[test]
    fn titles() {
        assert_eq!(title_from("\n  Investiga X\nmás"), "Investiga X");
        assert_eq!(title_from(&"a".repeat(100)).chars().count(), 81);
    }
}
