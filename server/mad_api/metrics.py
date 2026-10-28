"""Observability: Prometheus metrics (`GET /metrics`, bearer `MAD_METRICS_TOKEN`) and structured
JSON logs (`MAD_LOG_JSON=true`). Labels never carry goal text, employee names or secrets.
GPU and VRAM come from vLLM's own `/metrics`, scraped by the `observability` profile.
"""

from __future__ import annotations

import json
import logging
import time

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest

REGISTRY = CollectorRegistry(auto_describe=True)

GOALS = Counter("mad_goals_total", "Goals that reached a final state", ["state"], registry=REGISTRY)
GOALS_ACTIVE = Gauge("mad_goals_active", "Goals running in this process", registry=REGISTRY)
TASKS = Counter("mad_tasks_total", "Finished task attempts", ["agent", "state"], registry=REGISTRY)
TASK_SECONDS = Histogram(
    "mad_task_seconds",
    "Duration of task attempts",
    ["agent"],
    buckets=(1, 5, 15, 30, 60, 120, 300, 600, 1800),
    registry=REGISTRY,
)
TASKS_RUNNING = Gauge("mad_tasks_running", "Tasks running now (queue depth)", registry=REGISTRY)
AGENTS_WAITING = Gauge(
    "mad_agents_waiting", "Agent runs waiting for a free slot (MAD_AGENT_CONCURRENCY)", registry=REGISTRY
)
MODEL_SECONDS = Histogram(
    "mad_model_seconds",
    "Latency of MAD's own model calls",
    ["role", "model"],
    buckets=(0.25, 0.5, 1, 2, 5, 10, 30, 60, 120, 300),
    registry=REGISTRY,
)
MODEL_ERRORS = Counter("mad_model_errors_total", "Failed model calls", ["role", "kind"], registry=REGISTRY)
# Model Router queues (model_gate.py): per model alias, never per goal or employee.
MODEL_ACTIVE = Gauge("mad_model_active", "Model calls running now", ["model"], registry=REGISTRY)
MODEL_QUEUED = Gauge("mad_model_queued", "Model calls waiting for a slot", ["model"], registry=REGISTRY)
MODEL_WAIT_SECONDS = Histogram(
    "mad_model_wait_seconds",
    "Time a model call waited for a slot",
    ["model", "priority"],
    buckets=(0.1, 0.5, 1, 2, 5, 10, 30, 60, 120, 300),
    registry=REGISTRY,
)
MODEL_REJECTED = Counter(
    "mad_model_rejected_total",
    "Model calls refused because the queue was full",
    ["model", "priority"],
    registry=REGISTRY,
)
TOKENS = Counter("mad_tokens_total", "Tokens used", ["model", "kind"], registry=REGISTRY)
USD = Counter("mad_usd_total", "Cost in USD", ["model"], registry=REGISTRY)
GUARD = Counter("mad_guard_verdicts_total", "Safety Guard verdicts", ["where", "result"], registry=REGISTRY)
APPROVALS = Counter("mad_approvals_total", "Approvals by kind and result", ["kind", "result"], registry=REGISTRY)
APPROVAL_SECONDS = Histogram(
    "mad_approval_wait_seconds",
    "Time until an approval was decided",
    ["kind"],
    buckets=(5, 15, 30, 60, 300, 900, 1800, 3600, 7200),
    registry=REGISTRY,
)
TOOLS = Counter("mad_tool_calls_total", "Agent tool calls", ["tool", "result"], registry=REGISTRY)
POLICY = Counter("mad_policy_decisions_total", "Policy decisions", ["kind", "decision"], registry=REGISTRY)
HTTP_LIMITED = Counter("mad_rate_limited_total", "Requests refused by the rate limit", registry=REGISTRY)
RELEASES = Counter("mad_releases_total", "Releases that reached a final state", ["kind", "state"], registry=REGISTRY)
RELEASE_STEPS = Counter("mad_release_steps_total", "Finished release steps", ["kind", "status"], registry=REGISTRY)
RELEASE_COMMAND_SECONDS = Histogram(
    "mad_release_command_seconds",
    "Duration of deploy, health check and rollback commands",
    ["kind", "environment"],
    buckets=(1, 5, 15, 30, 60, 120, 300, 600, 1800, 3600),
    registry=REGISTRY,
)


def render() -> bytes:
    return generate_latest(REGISTRY)


class Timer:
    def __init__(self) -> None:
        self.start = time.monotonic()

    @property
    def seconds(self) -> float:
        return time.monotonic() - self.start


_STD = set(logging.LogRecord("", 0, "", 0, "", None, None).__dict__) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": round(record.created, 3),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        out.update({k: v for k, v in record.__dict__.items() if k not in _STD and not k.startswith("_")})
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, ensure_ascii=False, default=str)


def setup_logging(json_logs: bool) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter() if json_logs else logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger = logging.getLogger("mad")
    logger.handlers[:] = [handler]
    logger.setLevel(logging.INFO)
    logger.propagate = False
