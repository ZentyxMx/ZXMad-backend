//! Per-goal audit log (JSONL): plans, task runs, tool calls, model calls, approvals and
//! artifacts. Details are short descriptions: never file contents, prompts or secrets.

use std::fs::OpenOptions;
use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::sync::Mutex;

use serde::{Deserialize, Serialize};

use super::rag::now_ms;

pub const MAX_DETAIL_CHARS: usize = 300;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub enum AuditKind {
    Goal,
    Plan,
    Task,
    Tool,
    Model,
    Approval,
    Artifact,
    Knowledge,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct AuditEntry {
    pub at: u64,
    pub kind: AuditKind,
    pub task_id: Option<String>,
    pub detail: String,
}

pub struct AuditLog {
    dir: PathBuf,
    lock: Mutex<()>,
}

impl AuditLog {
    pub fn new(dir: PathBuf) -> Self {
        Self { dir, lock: Mutex::new(()) }
    }

    fn path(&self, goal_id: &str) -> PathBuf {
        self.dir.join(format!("{goal_id}.jsonl"))
    }

    pub fn record(&self, goal_id: &str, kind: AuditKind, task_id: Option<&str>, detail: impl Into<String>) {
        let detail: String = detail.into();
        let detail = if detail.chars().count() > MAX_DETAIL_CHARS {
            detail.chars().take(MAX_DETAIL_CHARS - 1).collect::<String>() + "…"
        } else {
            detail
        };
        let entry = AuditEntry { at: now_ms(), kind, task_id: task_id.map(str::to_string), detail };
        let _guard = self.lock.lock().unwrap_or_else(|e| e.into_inner());
        let result = std::fs::create_dir_all(&self.dir).and_then(|_| {
            let mut f = OpenOptions::new().create(true).append(true).open(self.path(goal_id))?;
            let line = serde_json::to_string(&entry).map_err(std::io::Error::other)?;
            writeln!(f, "{line}")
        });
        if let Err(e) = result {
            log::warn!("audit write failed: goal={goal_id} error={e}");
        }
    }

    pub fn read(&self, goal_id: &str) -> Vec<AuditEntry> {
        let Ok(f) = std::fs::File::open(self.path(goal_id)) else {
            return Vec::new();
        };
        BufReader::new(f)
            .lines()
            .map_while(Result::ok)
            .filter_map(|l| serde_json::from_str(&l).ok())
            .collect()
    }

    pub fn remove(&self, goal_id: &str) {
        let _ = std::fs::remove_file(self.path(goal_id));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn appends_and_reads() {
        let dir = tempfile::tempdir().unwrap();
        let log = AuditLog::new(dir.path().join("audit"));
        log.record("g1", AuditKind::Plan, None, "3 tasks");
        log.record("g1", AuditKind::Tool, Some("t1"), "x".repeat(400));
        let entries = log.read("g1");
        assert_eq!(entries.len(), 2);
        assert_eq!(entries[1].task_id.as_deref(), Some("t1"));
        assert_eq!(entries[1].detail.chars().count(), MAX_DETAIL_CHARS);
        assert!(log.read("other").is_empty());
        log.remove("g1");
        assert!(log.read("g1").is_empty());
    }
}
