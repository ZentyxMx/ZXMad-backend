//! Spending limits in estimated USD: per goal and per day. The day total is persisted so a
//! restart does not reset it.

use std::path::PathBuf;
use std::sync::Mutex;

use serde::{Deserialize, Serialize};

use crate::atomic::{read_json, write_json_atomic};

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct DaySpend {
    day: String,
    usd: f64,
}

/// `YYYY-MM-DD` in UTC for a unix time in milliseconds.
pub fn day_of(ms: u64) -> String {
    let days = (ms / 86_400_000) as i64;
    // Civil-from-days (Howard Hinnant), valid for the whole u64 range we care about.
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = if m <= 2 { y + 1 } else { y };
    format!("{y:04}-{m:02}-{d:02}")
}

pub struct DayBudget {
    path: PathBuf,
    state: Mutex<DaySpend>,
}

impl DayBudget {
    pub fn load(path: PathBuf) -> Self {
        let state = read_json::<DaySpend>(&path).ok().flatten().unwrap_or_default();
        Self { path, state: Mutex::new(state) }
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, DaySpend> {
        self.state.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn spent(&self, now_ms: u64) -> f64 {
        let s = self.lock();
        if s.day == day_of(now_ms) { s.usd } else { 0.0 }
    }

    pub fn add(&self, usd: f64, now_ms: u64) -> f64 {
        if !(usd.is_finite() && usd > 0.0) {
            return self.spent(now_ms);
        }
        let mut s = self.lock();
        let today = day_of(now_ms);
        if s.day != today {
            *s = DaySpend { day: today, usd: 0.0 };
        }
        s.usd += usd;
        let snapshot = s.clone();
        drop(s);
        if let Err(e) = write_json_atomic(&self.path, &snapshot) {
            log::warn!("could not persist the daily spend: {e}");
        }
        snapshot.usd
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Limit {
    Goal { spent: f64, budget: f64 },
    Daily { spent: f64, budget: f64 },
}

/// The first limit reached, if any. A zero budget means "free models only".
pub fn check(goal_spent: f64, goal_budget: f64, day_spent: f64, day_budget: f64, allow_over_daily: bool) -> Option<Limit> {
    if goal_spent >= goal_budget && goal_spent > 0.0 {
        return Some(Limit::Goal { spent: goal_spent, budget: goal_budget });
    }
    if !allow_over_daily && day_spent >= day_budget && day_spent > 0.0 {
        return Some(Limit::Daily { spent: day_spent, budget: day_budget });
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn civil_dates() {
        assert_eq!(day_of(0), "1970-01-01");
        assert_eq!(day_of(1_790_985_600_000), "2026-10-03");
        assert_eq!(day_of(951_782_400_000), "2000-02-29");
    }

    #[test]
    fn day_budget_resets_daily_and_persists() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("spend.json");
        let day1 = 1_790_985_600_000u64;
        let b = DayBudget::load(path.clone());
        assert_eq!(b.add(0.5, day1), 0.5);
        assert_eq!(b.add(0.25, day1 + 1000), 0.75);
        assert_eq!(b.add(f64::NAN, day1), 0.75);
        assert_eq!(DayBudget::load(path).spent(day1 + 5), 0.75);
        assert_eq!(b.spent(day1 + 86_400_000), 0.0);
        assert_eq!(b.add(1.0, day1 + 86_400_000), 1.0);
    }

    #[test]
    fn limits() {
        assert_eq!(check(0.0, 0.0, 0.0, 0.0, false), None);
        assert_eq!(check(2.0, 2.0, 2.0, 10.0, false), Some(Limit::Goal { spent: 2.0, budget: 2.0 }));
        assert_eq!(check(1.0, 2.0, 10.0, 10.0, false), Some(Limit::Daily { spent: 10.0, budget: 10.0 }));
        assert_eq!(check(1.0, 2.0, 10.0, 10.0, true), None);
    }
}
