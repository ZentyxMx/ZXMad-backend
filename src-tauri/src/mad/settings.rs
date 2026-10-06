//! MAD settings: autonomy, budget and hard limits. Sanitized into safe ranges.

use serde::{Deserialize, Serialize};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize, Default)]
#[serde(rename_all = "lowercase")]
pub enum Autonomy {
    /// Plans and proposes; executes nothing.
    Advisor,
    /// Default: reads, generates and writes into its own folders; anything else asks.
    #[default]
    Assistant,
    /// Actions in an explicit allow list pass on their own; everything else still asks.
    Autonomous,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default, rename_all = "camelCase")]
pub struct MadSettings {
    pub autonomy: Autonomy,
    /// Estimated USD per goal before MAD pauses and asks.
    pub goal_budget_usd: f64,
    /// Estimated USD per day across all goals.
    pub daily_budget_usd: f64,
    /// Tasks running at the same time.
    pub concurrency: u32,
    /// Tasks per goal.
    pub max_tasks: u32,
    /// Tool rounds per task.
    pub max_rounds: u32,
    /// Attempts after a failure before the task is given up (retry or reassign).
    pub max_retries: u32,
    /// Wall-clock limit per task, in seconds.
    pub task_timeout_secs: u64,
    /// Dense embeddings for the knowledge base (sends chunk text to the embedding provider).
    pub semantic_search: bool,
    /// Rerank retrieved excerpts with a cross-encoder (sends query and excerpts).
    pub rerank: bool,
    /// Check the final answer against the evidence.
    pub verify: bool,
    /// Organization MAD server. When enabled, goals run there instead of on this machine.
    pub server: ServerSettings,
}

/// Connection to a MAD server (`server/`). The employee token lives in the OS credential
/// store (`mad_server_token`), never here.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(default, rename_all = "camelCase")]
pub struct ServerSettings {
    pub enabled: bool,
    pub url: String,
}

impl ServerSettings {
    fn sanitize(&mut self) {
        self.url = self.url.trim().trim_end_matches('/').chars().take(500).collect();
        if self.enabled && crate::mad::remote::base_url(&self.url).is_err() {
            self.enabled = false;
        }
    }
}

impl Default for MadSettings {
    fn default() -> Self {
        Self {
            autonomy: Autonomy::Assistant,
            goal_budget_usd: 2.0,
            daily_budget_usd: 10.0,
            concurrency: 4,
            max_tasks: 30,
            max_rounds: 8,
            max_retries: 1,
            task_timeout_secs: 600,
            semantic_search: false,
            rerank: false,
            verify: true,
            server: ServerSettings::default(),
        }
    }
}

pub const MAX_TASKS_LIMIT: u32 = 30;

fn clamp_usd(v: f64, max: f64) -> f64 {
    if v.is_finite() { v.clamp(0.0, max) } else { 0.0 }
}

impl MadSettings {
    pub fn sanitize(&mut self) {
        self.goal_budget_usd = clamp_usd(self.goal_budget_usd, 1_000.0);
        self.daily_budget_usd = clamp_usd(self.daily_budget_usd, 10_000.0);
        self.concurrency = self.concurrency.clamp(1, 8);
        self.max_tasks = self.max_tasks.clamp(1, MAX_TASKS_LIMIT);
        self.max_rounds = self.max_rounds.clamp(1, 20);
        self.max_retries = self.max_retries.min(3);
        self.task_timeout_secs = self.task_timeout_secs.clamp(30, 3_600);
        self.server.sanitize();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sanitizes_into_safe_ranges() {
        let mut s = MadSettings {
            goal_budget_usd: f64::NAN,
            daily_budget_usd: -3.0,
            concurrency: 99,
            max_tasks: 0,
            max_rounds: 500,
            max_retries: 9,
            task_timeout_secs: 1,
            ..MadSettings::default()
        };
        s.sanitize();
        assert_eq!(s.goal_budget_usd, 0.0);
        assert_eq!(s.daily_budget_usd, 0.0);
        assert_eq!(s.concurrency, 8);
        assert_eq!(s.max_tasks, 1);
        assert_eq!(s.max_rounds, 20);
        assert_eq!(s.max_retries, 3);
        assert_eq!(s.task_timeout_secs, 30);
    }

    #[test]
    fn server_needs_a_valid_url() {
        let mut s = ServerSettings { enabled: true, url: " https://mad.example.com/ ".into() };
        s.sanitize();
        assert!(s.enabled);
        assert_eq!(s.url, "https://mad.example.com");
        let mut s = ServerSettings { enabled: true, url: "http://10.0.0.5:8080".into() };
        s.sanitize();
        assert!(!s.enabled, "plain http outside this machine exposes the token");
    }
}
