//! Plans as typed, validated data. The planner model answers with JSON; nothing runs until
//! Rust has checked it: known agents, unique ids, existing dependencies, no cycles, limits.

use std::collections::{HashMap, HashSet};

use serde::{Deserialize, Serialize};

pub const MAX_TITLE_CHARS: usize = 120;
pub const MAX_INSTRUCTION_CHARS: usize = 4_000;
pub const MAX_SUMMARY_CHARS: usize = 600;

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct PlanDraft {
    #[serde(default)]
    pub summary: String,
    #[serde(default)]
    pub tasks: Vec<TaskDraft>,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct TaskDraft {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub agent: String,
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub instructions: String,
    #[serde(default, alias = "depends_on", alias = "deps")]
    pub depends_on: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct PlannedTask {
    pub id: String,
    pub agent: String,
    pub title: String,
    pub instructions: String,
    pub depends_on: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Plan {
    pub summary: String,
    /// Topologically sorted: every task comes after its dependencies.
    pub tasks: Vec<PlannedTask>,
}

#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum PlanError {
    #[error("the answer has no JSON object")]
    NoJson,
    #[error("invalid JSON: {0}")]
    Json(String),
    #[error("the plan has no tasks")]
    Empty,
    #[error("too many tasks ({count}); the maximum is {max}")]
    TooMany { count: usize, max: usize },
    #[error("invalid task id '{0}': use 1-24 lowercase letters, digits, '-' or '_'")]
    InvalidId(String),
    #[error("duplicate task id '{0}'")]
    DuplicateId(String),
    #[error("task '{task}' uses unknown agent '{agent}'")]
    UnknownAgent { task: String, agent: String },
    #[error("task '{0}' has no title")]
    MissingTitle(String),
    #[error("task '{task}' depends on unknown task '{dep}'")]
    UnknownDependency { task: String, dep: String },
    #[error("task '{0}' depends on itself")]
    SelfDependency(String),
    #[error("the dependencies form a cycle: {}", .0.join(" → "))]
    Cycle(Vec<String>),
}

/// Finds the first balanced JSON object in a model answer (code fences and prose around
/// it are ignored). Braces inside strings are handled.
pub fn extract_json(text: &str) -> Option<&str> {
    let start = text.find('{')?;
    let bytes = text.as_bytes();
    let (mut depth, mut in_str, mut escaped) = (0i32, false, false);
    for (i, &b) in bytes.iter().enumerate().skip(start) {
        if in_str {
            match b {
                _ if escaped => escaped = false,
                b'\\' => escaped = true,
                b'"' => in_str = false,
                _ => {}
            }
            continue;
        }
        match b {
            b'"' => in_str = true,
            b'{' => depth += 1,
            b'}' => {
                depth -= 1;
                if depth == 0 {
                    return text.get(start..=i);
                }
            }
            _ => {}
        }
    }
    None
}

fn valid_id(id: &str) -> bool {
    (1..=24).contains(&id.len())
        && id.chars().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-' || c == '_')
}

fn clip(s: &str, max: usize) -> String {
    let t = s.trim();
    if t.chars().count() <= max {
        t.to_string()
    } else {
        let mut out: String = t.chars().take(max.saturating_sub(1)).collect();
        out.push('…');
        out
    }
}

pub fn parse_plan(text: &str, agents: &[&str], max_tasks: usize) -> Result<Plan, Vec<PlanError>> {
    let json = extract_json(text).ok_or_else(|| vec![PlanError::NoJson])?;
    let draft: PlanDraft =
        serde_json::from_str(json).map_err(|e| vec![PlanError::Json(e.to_string())])?;
    validate(draft, agents, max_tasks)
}

/// Checks a draft and returns every problem found, so a repair prompt can list them all.
pub fn validate(draft: PlanDraft, agents: &[&str], max_tasks: usize) -> Result<Plan, Vec<PlanError>> {
    let mut errors = Vec::new();
    if draft.tasks.is_empty() {
        return Err(vec![PlanError::Empty]);
    }
    if draft.tasks.len() > max_tasks {
        errors.push(PlanError::TooMany { count: draft.tasks.len(), max: max_tasks });
    }
    let mut seen = HashSet::new();
    let mut tasks = Vec::with_capacity(draft.tasks.len());
    for t in draft.tasks {
        let id = t.id.trim().to_lowercase();
        if !valid_id(&id) {
            errors.push(PlanError::InvalidId(t.id.clone()));
        } else if !seen.insert(id.clone()) {
            errors.push(PlanError::DuplicateId(id.clone()));
        }
        let agent = t.agent.trim().to_lowercase();
        if !agents.contains(&agent.as_str()) {
            errors.push(PlanError::UnknownAgent { task: id.clone(), agent: t.agent.clone() });
        }
        if t.title.trim().is_empty() {
            errors.push(PlanError::MissingTitle(id.clone()));
        }
        let mut deps: Vec<String> = t.depends_on.iter().map(|d| d.trim().to_lowercase()).collect();
        deps.sort();
        deps.dedup();
        tasks.push(PlannedTask {
            title: clip(&t.title, MAX_TITLE_CHARS),
            instructions: clip(&t.instructions, MAX_INSTRUCTION_CHARS),
            id,
            agent,
            depends_on: deps,
        });
    }
    for t in &tasks {
        for d in &t.depends_on {
            if *d == t.id {
                errors.push(PlanError::SelfDependency(t.id.clone()));
            } else if !seen.contains(d) {
                errors.push(PlanError::UnknownDependency { task: t.id.clone(), dep: d.clone() });
            }
        }
    }
    if !errors.is_empty() {
        return Err(errors);
    }
    let order = topo_order(&tasks).map_err(|cycle| vec![PlanError::Cycle(cycle)])?;
    let mut by_id: HashMap<String, PlannedTask> = tasks.into_iter().map(|t| (t.id.clone(), t)).collect();
    let sorted = order.into_iter().filter_map(|id| by_id.remove(&id)).collect();
    Ok(Plan { summary: clip(&draft.summary, MAX_SUMMARY_CHARS), tasks: sorted })
}

/// Kahn's algorithm, stable on the original order. On a cycle, returns its members.
pub fn topo_order(tasks: &[PlannedTask]) -> Result<Vec<String>, Vec<String>> {
    let mut indegree: HashMap<&str, usize> = tasks.iter().map(|t| (t.id.as_str(), t.depends_on.len())).collect();
    let mut order = Vec::with_capacity(tasks.len());
    let mut done: HashSet<&str> = HashSet::new();
    loop {
        let next = tasks
            .iter()
            .find(|t| !done.contains(t.id.as_str()) && indegree.get(t.id.as_str()) == Some(&0));
        let Some(t) = next else { break };
        done.insert(t.id.as_str());
        order.push(t.id.clone());
        for other in tasks {
            if other.depends_on.iter().any(|d| d == &t.id)
                && let Some(n) = indegree.get_mut(other.id.as_str())
            {
                *n = n.saturating_sub(1);
            }
        }
    }
    if order.len() == tasks.len() {
        Ok(order)
    } else {
        Err(tasks.iter().filter(|t| !done.contains(t.id.as_str())).map(|t| t.id.clone()).collect())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const AGENTS: &[&str] = &["retriever", "research", "analyst", "docs"];

    #[test]
    fn parses_fenced_json_and_sorts_topologically() {
        let answer = r#"Claro, este es el plan:
```json
{"summary":"Investigar y documentar",
 "tasks":[
  {"id":"doc","agent":"docs","title":"Escribir guía","instructions":"Usa {llaves}","dependsOn":["r1","R2"]},
  {"id":"r1","agent":"retriever","title":"Buscar aprobaciones","instructions":"…"},
  {"id":"r2","agent":"Research","title":"Buscar personaje","depends_on":[]}
 ]}
```"#;
        let plan = parse_plan(answer, AGENTS, 30).unwrap();
        let ids: Vec<_> = plan.tasks.iter().map(|t| t.id.as_str()).collect();
        assert_eq!(ids, vec!["r1", "r2", "doc"]);
        assert_eq!(plan.tasks[1].agent, "research");
        assert_eq!(plan.tasks[2].depends_on, vec!["r1", "r2"]);
        assert_eq!(plan.tasks[2].instructions, "Usa {llaves}");
    }

    #[test]
    fn reports_every_problem() {
        let text = r#"{"tasks":[
          {"id":"A B","agent":"docs","title":"x"},
          {"id":"t1","agent":"hacker","title":""},
          {"id":"t1","agent":"docs","title":"y","dependsOn":["t1","zz"]}
        ]}"#;
        let errors = parse_plan(text, AGENTS, 30).unwrap_err();
        assert!(errors.contains(&PlanError::InvalidId("A B".into())));
        assert!(errors.contains(&PlanError::UnknownAgent { task: "t1".into(), agent: "hacker".into() }));
        assert!(errors.contains(&PlanError::MissingTitle("t1".into())));
        assert!(errors.contains(&PlanError::DuplicateId("t1".into())));
        assert!(errors.contains(&PlanError::SelfDependency("t1".into())));
        assert!(errors.contains(&PlanError::UnknownDependency { task: "t1".into(), dep: "zz".into() }));
    }

    #[test]
    fn rejects_cycles_limits_and_garbage() {
        let cycle = r#"{"tasks":[
          {"id":"a","agent":"docs","title":"a","dependsOn":["c"]},
          {"id":"b","agent":"docs","title":"b","dependsOn":["a"]},
          {"id":"c","agent":"docs","title":"c","dependsOn":["b"]},
          {"id":"d","agent":"docs","title":"d"}
        ]}"#;
        match parse_plan(cycle, AGENTS, 30).unwrap_err().as_slice() {
            [PlanError::Cycle(members)] => assert_eq!(members, &vec!["a", "b", "c"]),
            other => panic!("unexpected {other:?}"),
        }
        let many = format!(
            r#"{{"tasks":[{}]}}"#,
            (0..5).map(|i| format!(r#"{{"id":"t{i}","agent":"docs","title":"x"}}"#)).collect::<Vec<_>>().join(",")
        );
        assert_eq!(parse_plan(&many, AGENTS, 4).unwrap_err(), vec![PlanError::TooMany { count: 5, max: 4 }]);
        assert_eq!(parse_plan("no hay plan", AGENTS, 4).unwrap_err(), vec![PlanError::NoJson]);
        assert_eq!(parse_plan(r#"{"tasks":[]}"#, AGENTS, 4).unwrap_err(), vec![PlanError::Empty]);
        assert!(matches!(parse_plan("{\"tasks\": [", AGENTS, 4).unwrap_err()[0], PlanError::NoJson));
    }

    #[test]
    fn extract_json_handles_braces_in_strings() {
        assert_eq!(extract_json(r#"x {"a":"}{","b":{"c":1}} y"#), Some(r#"{"a":"}{","b":{"c":1}}"#));
        assert_eq!(extract_json(r#"{"a":"\"}"}"#), Some(r#"{"a":"\"}"}"#));
        assert_eq!(extract_json("{ abierto"), None);
    }

    #[test]
    fn clips_long_text() {
        let long = "x".repeat(MAX_TITLE_CHARS + 50);
        let text = format!(r#"{{"tasks":[{{"id":"a","agent":"docs","title":"{long}"}}]}}"#);
        let plan = parse_plan(&text, AGENTS, 3).unwrap();
        assert_eq!(plan.tasks[0].title.chars().count(), MAX_TITLE_CHARS);
    }
}
