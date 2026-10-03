//! Goal history on disk: `mad/goals/<id>.json`, written atomically. On startup, goals that
//! were still active when MADI closed are marked as interrupted.

use std::path::PathBuf;

use super::goal::{Goal, GoalState, GoalSummary, TaskState};
use crate::atomic::{read_json, write_json_atomic};
use crate::error::AppResult;

pub const MAX_GOALS: usize = 200;

pub struct GoalStore {
    dir: PathBuf,
}

pub fn valid_goal_id(id: &str) -> bool {
    !id.is_empty() && id.len() <= 64 && id.chars().all(|c| c.is_ascii_alphanumeric() || c == '-')
}

impl GoalStore {
    pub fn new(dir: PathBuf) -> Self {
        Self { dir }
    }

    fn path(&self, id: &str) -> PathBuf {
        self.dir.join(format!("{id}.json"))
    }

    pub fn save(&self, goal: &Goal) -> AppResult<()> {
        write_json_atomic(&self.path(&goal.id), goal)
    }

    pub fn load(&self, id: &str) -> AppResult<Option<Goal>> {
        if !valid_goal_id(id) {
            return Ok(None);
        }
        read_json(&self.path(id))
    }

    pub fn delete(&self, id: &str) -> AppResult<()> {
        if valid_goal_id(id) {
            let p = self.path(id);
            if p.exists() {
                std::fs::remove_file(p)?;
            }
        }
        Ok(())
    }

    /// Every stored goal, newest first. Interrupted ones are fixed and saved again; the
    /// oldest beyond [`MAX_GOALS`] are returned in the second list for cleanup.
    pub fn load_all(&self, now: u64) -> (Vec<Goal>, Vec<String>) {
        let mut goals = Vec::new();
        if let Ok(entries) = std::fs::read_dir(&self.dir) {
            for e in entries.filter_map(Result::ok) {
                let name = e.file_name().to_string_lossy().into_owned();
                let Some(id) = name.strip_suffix(".json") else { continue };
                match self.load(id) {
                    Ok(Some(g)) => goals.push(g),
                    Ok(None) => {}
                    Err(err) => log::warn!("goal file unreadable: id={id} error={err}"),
                }
            }
        }
        for g in goals.iter_mut().filter(|g| g.state.is_active()) {
            g.state = GoalState::Failed;
            g.error = Some("interrupted: MADI was closed while this goal was running".into());
            g.updated_at = now;
            for t in g.tasks.iter_mut().filter(|t| !t.state.is_terminal()) {
                t.state = TaskState::Cancelled;
                t.ended_at = Some(now);
            }
            if let Err(e) = self.save(g) {
                log::warn!("could not mark goal as interrupted: {e}");
            }
        }
        goals.sort_by(|a, b| b.created_at.cmp(&a.created_at));
        let extra: Vec<String> = goals.iter().skip(MAX_GOALS).map(|g| g.id.clone()).collect();
        goals.truncate(MAX_GOALS);
        (goals, extra)
    }

    pub fn summaries(goals: &[Goal]) -> Vec<GoalSummary> {
        goals.iter().map(Goal::summary).collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::mad::goal::tests::goal_with;

    #[test]
    fn round_trip_and_interrupted_goals() {
        let dir = tempfile::tempdir().unwrap();
        let store = GoalStore::new(dir.path().to_path_buf());
        let mut running = goal_with(&[("a", &[])]);
        running.id = "g-run".into();
        running.created_at = 2;
        running.task_mut("a").unwrap().state = TaskState::Running;
        let mut done = goal_with(&[("a", &[])]);
        done.id = "g-done".into();
        done.state = GoalState::Done;
        done.created_at = 1;
        store.save(&running).unwrap();
        store.save(&done).unwrap();
        let (goals, extra) = store.load_all(99);
        assert!(extra.is_empty());
        assert_eq!(goals[0].id, "g-run");
        assert_eq!(goals[0].state, GoalState::Failed);
        assert_eq!(goals[0].tasks[0].state, TaskState::Cancelled);
        assert_eq!(store.load("g-run").unwrap().unwrap().state, GoalState::Failed);
        assert_eq!(goals[1].state, GoalState::Done);
        store.delete("g-done").unwrap();
        assert!(store.load("g-done").unwrap().is_none());
        assert!(store.load("../etc").unwrap().is_none());
    }
}
