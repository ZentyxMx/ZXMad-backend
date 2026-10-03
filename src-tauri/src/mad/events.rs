//! Events MAD emits to the frontend on the `madi:mad` channel. The frontend validates each
//! one with `parseMadEvent` before applying it.

use std::sync::Arc;

use serde::Serialize;

use super::goal::{Artifact, Evidence, GoalState, GoalSummary, LogLine, Task, Verification};
use super::rag::{CollectionInfo, Progress};
use crate::llm::Usage;

pub const CHANNEL: &str = "madi:mad";

#[derive(Clone, Debug, PartialEq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ApprovalView {
    pub id: String,
    pub goal_id: String,
    pub task_id: Option<String>,
    #[serde(flatten)]
    pub kind: ApprovalKind,
    pub created_at: u64,
}

/// What is being approved. Plain data: the UI renders it as text, never as HTML.
#[derive(Clone, Debug, PartialEq, Serialize)]
#[serde(tag = "kind", rename_all = "camelCase")]
pub enum ApprovalKind {
    #[serde(rename_all = "camelCase")]
    Budget { spent_usd: f64, budget_usd: f64, proposed_usd: f64, daily: bool },
}

#[derive(Clone, Debug, PartialEq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct QuestionView {
    pub id: String,
    pub goal_id: String,
    pub task_id: String,
    pub text: String,
    pub created_at: u64,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
#[serde(tag = "type", rename_all = "camelCase")]
pub enum MadEvent {
    Goal { goal: GoalSummary },
    #[serde(rename_all = "camelCase")]
    Plan { goal_id: String, summary: String, tasks: Vec<Task> },
    #[serde(rename_all = "camelCase")]
    Task { goal_id: String, task: Box<Task> },
    #[serde(rename_all = "camelCase")]
    Log { goal_id: String, task_id: String, line: LogLine },
    #[serde(rename_all = "camelCase")]
    Cost { goal_id: String, spent_usd: f64, budget_usd: f64, day_spent_usd: f64, day_budget_usd: f64, usage: Usage },
    #[serde(rename_all = "camelCase")]
    Evidence { goal_id: String, items: Vec<Evidence> },
    #[serde(rename_all = "camelCase")]
    Artifact { goal_id: String, artifact: Artifact },
    #[serde(rename_all = "camelCase")]
    AnswerDelta { goal_id: String, text: String },
    #[serde(rename_all = "camelCase")]
    Done {
        goal_id: String,
        state: GoalState,
        answer: Option<String>,
        verification: Option<Verification>,
        error: Option<String>,
    },
    Approval { approval: ApprovalView },
    ApprovalClosed { id: String },
    Question { question: QuestionView },
    QuestionClosed { id: String },
    Kb { collections: Vec<CollectionInfo> },
    KbProgress { progress: Progress },
    #[serde(rename_all = "camelCase")]
    GoalDeleted { goal_id: String },
}

pub type Emitter = Arc<dyn Fn(MadEvent) + Send + Sync>;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn serializes_with_type_tags_and_camel_case() {
        let e = MadEvent::Approval {
            approval: ApprovalView {
                id: "a1".into(),
                goal_id: "g".into(),
                task_id: None,
                kind: ApprovalKind::Budget { spent_usd: 2.0, budget_usd: 2.0, proposed_usd: 4.0, daily: false },
                created_at: 1,
            },
        };
        let v = serde_json::to_value(&e).unwrap();
        assert_eq!(v["type"], "approval");
        assert_eq!(v["approval"]["kind"], "budget");
        assert_eq!(v["approval"]["proposedUsd"], 4.0);
        assert_eq!(v["approval"]["goalId"], "g");
        let d = serde_json::to_value(MadEvent::AnswerDelta { goal_id: "g".into(), text: "x".into() }).unwrap();
        assert_eq!(d["type"], "answerDelta");
        assert_eq!(d["goalId"], "g");
    }
}
