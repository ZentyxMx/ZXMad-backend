"""Plans as typed, validated data (port of `src-tauri/src/mad/plan.rs`).

The planner model answers with JSON; nothing runs until it is validated: known agents,
unique ids, existing dependencies, no cycles, limits. Every problem is reported so a repair
prompt can list them all.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

MAX_TITLE = 120
MAX_INSTRUCTIONS = 4_000
MAX_SUMMARY = 600
_ID = re.compile(r"^[a-z0-9_-]{1,24}$")


@dataclass
class PlannedTask:
    id: str
    agent: str
    title: str
    instructions: str
    depends_on: list[str] = field(default_factory=list)


@dataclass
class Plan:
    summary: str
    tasks: list[PlannedTask]  # topologically sorted


class PlanError(Exception):
    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def extract_json(text: str) -> str | None:
    """First balanced JSON object in a model answer; braces inside strings are handled."""
    start = text.find("{")
    if start < 0:
        return None
    depth, in_str, escaped = 0, False, False
    for i in range(start, len(text)):
        c = text[i]
        if in_str:
            if escaped:
                escaped = False
            elif c == "\\":
                escaped = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def _clip(s: object, n: int) -> str:
    text = str(s or "").strip()
    return text if len(text) <= n else text[: n - 1] + "…"


def parse_plan(text: str, agents: list[str], max_tasks: int) -> Plan:
    raw = extract_json(text)
    if raw is None:
        raise PlanError(["the answer has no JSON object"])
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise PlanError([f"invalid JSON: {e}"]) from e
    if not isinstance(data, dict):
        raise PlanError(["the plan must be a JSON object"])
    return validate(data, agents, max_tasks)


def validate(data: dict, agents: list[str], max_tasks: int) -> Plan:
    drafts = data.get("tasks") or []
    if not isinstance(drafts, list) or not drafts:
        raise PlanError(["the plan has no tasks"])
    problems: list[str] = []
    if len(drafts) > max_tasks:
        problems.append(f"too many tasks ({len(drafts)}); the maximum is {max_tasks}")
    seen: set[str] = set()
    tasks: list[PlannedTask] = []
    for d in drafts:
        if not isinstance(d, dict):
            problems.append("every task must be an object")
            continue
        tid = str(d.get("id", "")).strip().lower()
        if not _ID.match(tid):
            problems.append(f"invalid task id '{d.get('id', '')}': use 1-24 lowercase letters, digits, '-' or '_'")
        elif tid in seen:
            problems.append(f"duplicate task id '{tid}'")
        seen.add(tid)
        agent = str(d.get("agent", "")).strip().lower()
        if agent not in agents:
            problems.append(f"task '{tid}' uses unknown agent '{d.get('agent', '')}'")
        if not str(d.get("title", "")).strip():
            problems.append(f"task '{tid}' has no title")
        raw_deps = d.get("dependsOn", d.get("depends_on", d.get("deps", []))) or []
        deps = sorted({str(x).strip().lower() for x in raw_deps}) if isinstance(raw_deps, list) else []
        tasks.append(
            PlannedTask(
                tid, agent, _clip(d.get("title"), MAX_TITLE), _clip(d.get("instructions"), MAX_INSTRUCTIONS), deps
            )
        )
    for t in tasks:
        for dep in t.depends_on:
            if dep == t.id:
                problems.append(f"task '{t.id}' depends on itself")
            elif dep not in seen:
                problems.append(f"task '{t.id}' depends on unknown task '{dep}'")
    if problems:
        raise PlanError(problems)
    order, cycle = topo_order(tasks)
    if cycle:
        raise PlanError([f"the dependencies form a cycle: {' → '.join(cycle)}"])
    by_id = {t.id: t for t in tasks}
    return Plan(_clip(data.get("summary"), MAX_SUMMARY), [by_id[i] for i in order])


def topo_order(tasks: list[PlannedTask]) -> tuple[list[str], list[str]]:
    """Kahn's algorithm, stable on the original order. Returns (order, cycle members)."""
    indegree = {t.id: len(t.depends_on) for t in tasks}
    done: set[str] = set()
    order: list[str] = []
    while True:
        nxt = next((t for t in tasks if t.id not in done and indegree[t.id] == 0), None)
        if nxt is None:
            break
        done.add(nxt.id)
        order.append(nxt.id)
        for other in tasks:
            if nxt.id in other.depends_on:
                indegree[other.id] -= 1
    if len(order) == len(tasks):
        return order, []
    return order, [t.id for t in tasks if t.id not in done]
