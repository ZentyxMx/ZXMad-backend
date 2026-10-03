//! Pending approvals and questions. A task waits on a oneshot channel; the UI answers with
//! a command. Cancelling the goal drops the senders, so waiting tasks never hang.

use std::collections::HashMap;
use std::sync::Mutex;

use serde::{Deserialize, Serialize};
use tokio::sync::oneshot;

use super::events::{ApprovalView, QuestionView};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub enum Answer {
    Allow,
    Deny,
}

struct Pending<V, A> {
    view: V,
    goal_id: String,
    tx: oneshot::Sender<A>,
}

pub struct Inbox<V: Clone, A> {
    pending: Mutex<HashMap<String, Pending<V, A>>>,
}

impl<V: Clone, A> Default for Inbox<V, A> {
    fn default() -> Self {
        Self { pending: Mutex::new(HashMap::new()) }
    }
}

impl<V: Clone, A> Inbox<V, A> {
    fn lock(&self) -> std::sync::MutexGuard<'_, HashMap<String, Pending<V, A>>> {
        self.pending.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn open(&self, id: &str, goal_id: &str, view: V) -> oneshot::Receiver<A> {
        let (tx, rx) = oneshot::channel();
        self.lock().insert(id.to_string(), Pending { view, goal_id: goal_id.to_string(), tx });
        rx
    }

    /// Delivers an answer. False when the id is unknown or already closed.
    pub fn answer(&self, id: &str, answer: A) -> bool {
        match self.lock().remove(id) {
            Some(p) => p.tx.send(answer).is_ok(),
            None => false,
        }
    }

    pub fn close(&self, id: &str) -> bool {
        self.lock().remove(id).is_some()
    }

    /// Closes everything of a goal; returns the closed ids.
    pub fn close_goal(&self, goal_id: &str) -> Vec<String> {
        let mut map = self.lock();
        let ids: Vec<String> = map.iter().filter(|(_, p)| p.goal_id == goal_id).map(|(id, _)| id.clone()).collect();
        for id in &ids {
            map.remove(id);
        }
        ids
    }

    pub fn views(&self) -> Vec<V> {
        self.lock().values().map(|p| p.view.clone()).collect()
    }
}

pub type Approvals = Inbox<ApprovalView, Answer>;
pub type Questions = Inbox<QuestionView, String>;

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn answers_reach_the_waiting_task_once() {
        let q: Questions = Inbox::default();
        let view = QuestionView { id: "q1".into(), goal_id: "g".into(), task_id: "t".into(), text: "¿?".into(), created_at: 0 };
        let rx = q.open("q1", "g", view);
        assert_eq!(q.views().len(), 1);
        assert!(q.answer("q1", "sí".into()));
        assert!(!q.answer("q1", "otra".into()));
        assert_eq!(rx.await.unwrap(), "sí");
    }

    #[tokio::test]
    async fn closing_a_goal_releases_waiters() {
        let q: Questions = Inbox::default();
        let view = |id: &str| QuestionView { id: id.into(), goal_id: "g".into(), task_id: "t".into(), text: String::new(), created_at: 0 };
        let rx = q.open("q1", "g", view("q1"));
        let _other = q.open("q2", "h", QuestionView { goal_id: "h".into(), ..view("q2") });
        assert_eq!(q.close_goal("g"), vec!["q1"]);
        assert!(rx.await.is_err());
        assert_eq!(q.views().len(), 1);
    }
}
