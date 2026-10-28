"""Server-side tools of the MAD 3.0 Brain (Bloque A): the Tool Registry and Tool Executor.

Every tool declares its arguments (Pydantic, so the model's JSON is validated before anything
runs), its action class and risk (the Policy Engine decides with them, never the model), a time
limit and what it needs. `ToolCall.run` only executes a call the Brain already let through its
Action Gate (`Brain._chat_server_tool`): validation → policy/approval → execution → audit.

Tools whose integration is not configured stay in the registry with `available: false` and,
if called anyway, answer a typed `capability_unavailable` error: never a made-up result.

Notes and tasks are rows of the employee who asked (`NoteRow`, `TodoRow`); nobody else reads them.
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import math
import operator
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import or_, select

from .document_engine import DocumentEngine, DocumentError, DocumentSpec
from .integrations import IntegrationError, IntegrationManager
from .models import now_ms
from .policy import ActionClass, Risk
from .store import NoteRow, Store, TodoRow

MAX_RESULTS = 20


class ToolError(Exception):
    """A typed failure the model sees as data: `invalid_arguments`, `capability_unavailable`,
    `not_found`, `invalid_expression`…"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ToolContext:
    store: Store
    employee_id: str
    department_id: str
    goal_id: str | None
    locale: str = "es"
    # Where generated files go (the artifacts root); None = no Document Engine here.
    files: Path | None = None
    # The employee's connected services (integrations.py); None = no Integration Hub here.
    integrations: IntegrationManager | None = None


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class DatetimeArgs(Args):
    timezone: str = Field(default="UTC", max_length=64, description="IANA time zone, e.g. America/Mexico_City")


class CalculatorArgs(Args):
    expression: str = Field(min_length=1, max_length=300, description="Arithmetic expression, e.g. (1200*0.16)+45")


class NoteCreateArgs(Args):
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=20_000)
    tags: list[str] = Field(default_factory=list, max_length=10)


class NoteSearchArgs(Args):
    query: str = Field(default="", max_length=200, description="Words to look for; empty lists the latest notes")
    limit: int = Field(default=10, ge=1, le=MAX_RESULTS)


class TodoCreateArgs(Args):
    title: str = Field(min_length=1, max_length=300)
    detail: str = Field(default="", max_length=4_000)
    due: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$", description="YYYY-MM-DD")
    priority: Literal["low", "normal", "high"] = "normal"


class TodoListArgs(Args):
    status: Literal["open", "done", "all"] = "open"
    limit: int = Field(default=MAX_RESULTS, ge=1, le=50)


class JiraSearchArgs(Args):
    jql: str = Field(min_length=1, max_length=1_000, description="JQL, e.g. project = ATLAS AND status = Blocked")
    max_results: int = Field(default=20, ge=1, le=100)


class JiraCreateArgs(Args):
    project: str = Field(pattern=r"^[A-Z][A-Z0-9_]{1,9}$", description="Project key, e.g. ATLAS")
    summary: str = Field(min_length=1, max_length=255)
    description: str = Field(default="", max_length=10_000)
    issue_type: str = Field(default="Task", min_length=1, max_length=40)
    labels: list[str] = Field(default_factory=list, max_length=10)


class IntegrationArgs(Args):
    model_config = ConfigDict(extra="allow")


Runner = Callable[[ToolContext, Any], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class ServerTool:
    name: str
    description: str
    args: type[BaseModel]
    cls: ActionClass
    risk: Risk
    run: Runner
    timeout_s: float = 10.0
    # The integration it needs (`jira`, `email`…); None = always available.
    needs: str | None = None
    # Only for EXTERNAL_SIDE_EFFECT / DESTRUCTIVE tools: they always go through an approval card.
    approval: bool = False

    def schema(self) -> dict[str, Any]:
        params = self.args.model_json_schema()
        params.pop("title", None)
        return {
            "type": "function",
            "function": {"name": self.name, "description": self.description, "parameters": params},
        }

    def view(self, available: bool) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "actionClass": self.cls.value,
            "risk": self.risk.label,
            "timeoutS": self.timeout_s,
            "needs": self.needs,
            "approval": self.approval,
            "available": available,
            "input": self.args.model_json_schema(),
        }

    def parse(self, raw: dict[str, Any]) -> BaseModel:
        try:
            return self.args.model_validate(raw)
        except ValidationError as e:
            fields = ", ".join(".".join(str(p) for p in err["loc"]) or "arguments" for err in e.errors()[:5])
            raise ToolError("invalid_arguments", f"invalid or missing: {fields}") from e


# ---- calculator: a whitelist over Python's AST, never eval ------------------------------------

_BIN = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUNCS: dict[str, Callable[..., float]] = {
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sqrt": math.sqrt,
    "log": math.log,
    "log10": math.log10,
}
_CONSTS = {"pi": math.pi, "e": math.e}


def evaluate(expression: str) -> float | int:
    try:
        tree = ast.parse(expression.replace("^", "**"), mode="eval")
    except SyntaxError as e:
        raise ToolError("invalid_expression", "not an arithmetic expression") from e

    def walk(node: ast.AST) -> float | int:
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, int | float) and not isinstance(node.value, bool):
            return node.value
        if isinstance(node, ast.Name) and node.id in _CONSTS:
            return _CONSTS[node.id]
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
            return _UNARY[type(node.op)](walk(node.operand))
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN:
            left, right = walk(node.left), walk(node.right)
            if isinstance(node.op, ast.Pow) and (abs(right) > 100 or abs(left) > 1e6):
                raise ToolError("invalid_expression", "exponent too large")
            return _BIN[type(node.op)](left, right)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in _FUNCS
            and not node.keywords
            and len(node.args) <= 4
        ):
            return _FUNCS[node.func.id](*(walk(a) for a in node.args))
        raise ToolError("invalid_expression", f"not allowed: {type(node).__name__}")

    try:
        value = walk(tree)
    except ZeroDivisionError as e:
        raise ToolError("invalid_expression", "division by zero") from e
    except (ValueError, OverflowError, TypeError) as e:
        raise ToolError("invalid_expression", str(e)[:120]) from e
    if isinstance(value, float) and not math.isfinite(value):
        raise ToolError("invalid_expression", "result is not finite")
    return value


# ---- runners ------------------------------------------------------------------------------


async def _datetime(ctx: ToolContext, a: DatetimeArgs) -> dict[str, Any]:
    try:
        zone = ZoneInfo(a.timezone)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise ToolError("invalid_arguments", f"unknown time zone: {a.timezone}") from e
    now = datetime.now(UTC).astimezone(zone)
    return {
        "iso": now.isoformat(timespec="seconds"),
        "date": now.date().isoformat(),
        "weekday": now.strftime("%A"),
        "timezone": a.timezone,
    }


async def _calculator(ctx: ToolContext, a: CalculatorArgs) -> dict[str, Any]:
    return {"expression": a.expression, "result": evaluate(a.expression)}


def _note_view(row: NoteRow) -> dict[str, Any]:
    return {"id": row.id, "title": row.title, "body": row.body, "tags": row.tags, "updatedAt": row.updated_at}


def _todo_view(row: TodoRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "title": row.title,
        "detail": row.detail,
        "due": row.due,
        "priority": row.priority,
        "status": row.status,
    }


async def _note_create(ctx: ToolContext, a: NoteCreateArgs) -> dict[str, Any]:
    now = now_ms()
    row = NoteRow(
        id=f"nt-{uuid.uuid4().hex[:16]}",
        owner_id=ctx.employee_id,
        department_id=ctx.department_id,
        title=a.title,
        body=a.body,
        original=a.body,
        tags=[t[:40] for t in a.tags],
        origin="tool",
        goal_id=ctx.goal_id,
        created_at=now,
        updated_at=now,
    )
    with ctx.store.session.begin() as s:
        s.add(row)
    return {"created": _note_view(row)}


async def _note_search(ctx: ToolContext, a: NoteSearchArgs) -> dict[str, Any]:
    q = select(NoteRow).where(NoteRow.owner_id == ctx.employee_id, NoteRow.department_id == ctx.department_id)
    for word in a.query.split()[:6]:
        like = f"%{word[:40]}%"
        q = q.where(or_(NoteRow.title.ilike(like), NoteRow.body.ilike(like)))
    with ctx.store.session() as s:
        rows = list(s.scalars(q.order_by(NoteRow.updated_at.desc()).limit(a.limit)))
    return {"notes": [_note_view(r) for r in rows], "count": len(rows)}


async def _todo_create(ctx: ToolContext, a: TodoCreateArgs) -> dict[str, Any]:
    now = now_ms()
    row = TodoRow(
        id=f"td-{uuid.uuid4().hex[:16]}",
        owner_id=ctx.employee_id,
        department_id=ctx.department_id,
        title=a.title,
        detail=a.detail,
        due=a.due,
        priority=a.priority,
        status="open",
        origin="tool",
        goal_id=ctx.goal_id,
        created_at=now,
        updated_at=now,
    )
    with ctx.store.session.begin() as s:
        s.add(row)
    return {"created": _todo_view(row)}


async def _todo_list(ctx: ToolContext, a: TodoListArgs) -> dict[str, Any]:
    q = select(TodoRow).where(TodoRow.owner_id == ctx.employee_id, TodoRow.department_id == ctx.department_id)
    if a.status != "all":
        q = q.where(TodoRow.status == a.status)
    with ctx.store.session() as s:
        rows = list(s.scalars(q.order_by(TodoRow.due.is_(None), TodoRow.due, TodoRow.created_at).limit(a.limit)))
    return {"tasks": [_todo_view(r) for r in rows], "count": len(rows)}


async def _documents_generate(ctx: ToolContext, a: DocumentSpec) -> dict[str, Any]:
    if ctx.files is None:
        raise ToolError("capability_unavailable", "the document engine is not available here")
    engine = DocumentEngine(ctx.store, ctx.files)
    try:
        doc = await asyncio.to_thread(engine.generate, ctx.employee_id, ctx.department_id, a, ctx.goal_id)
    except DocumentError as e:
        raise ToolError("invalid_document", str(e)) from e
    latest = doc["versions"][-1]
    return {
        "document": {
            "id": doc["id"],
            "title": doc["title"],
            "format": doc["format"],
            "version": latest["version"],
            "size": latest["size"],
            "check": latest["check"],
            "url": latest["url"],
        }
    }


async def _jira(ctx: ToolContext) -> Any:
    if ctx.integrations is None:
        raise ToolError("capability_unavailable", "the Integration Hub is not available here")
    try:
        return await ctx.integrations.jira(ctx.employee_id, ctx.department_id)
    except IntegrationError as e:
        raise ToolError("capability_unavailable", e.message) from e


async def _jira_search(ctx: ToolContext, a: JiraSearchArgs) -> dict[str, Any]:
    client = await _jira(ctx)
    try:
        return await client.search(a.jql, a.max_results)
    except IntegrationError as e:
        raise ToolError(f"jira_{e.code}", e.message) from e


async def _jira_create(ctx: ToolContext, a: JiraCreateArgs) -> dict[str, Any]:
    client = await _jira(ctx)
    # The same approved action in the same run is the same issue: reconciled by this key, never duplicated.
    key = hashlib.sha256(json.dumps([ctx.goal_id, a.model_dump()], sort_keys=True).encode()).hexdigest()
    labels = [re.sub(r"[^A-Za-z0-9_-]", "-", label)[:60] for label in a.labels]
    try:
        return await client.create_issue(a.project, a.summary, a.description, a.issue_type, labels, key)
    except IntegrationError as e:
        raise ToolError(f"jira_{e.code}", e.message) from e


def _unavailable(integration: str) -> Runner:
    async def run(ctx: ToolContext, a: Args) -> dict[str, Any]:
        raise ToolError("capability_unavailable", f"the {integration} integration is not configured on this MAD")

    return run


TOOLS: dict[str, ServerTool] = {
    t.name: t
    for t in (
        ServerTool(
            "current_datetime",
            "Current date, time and weekday in a time zone. Use it for anything about today, now or relative dates.",
            DatetimeArgs,
            ActionClass.READ,
            Risk.LOW,
            _datetime,
        ),
        ServerTool(
            "calculator",
            "Exact arithmetic (+ - * / // % ^, parentheses, sqrt, round, abs, min, max, log). Use it for every number.",
            CalculatorArgs,
            ActionClass.READ,
            Risk.LOW,
            _calculator,
        ),
        ServerTool(
            "notes_create",
            "Saves a new note for the employee (title, body, tags). Only when the employee asks to keep something.",
            NoteCreateArgs,
            ActionClass.WRITE,
            Risk.LOW,
            _note_create,
        ),
        ServerTool(
            "notes_search",
            "Finds the employee's own notes by words in their title or text; an empty query lists the latest.",
            NoteSearchArgs,
            ActionClass.READ,
            Risk.LOW,
            _note_search,
        ),
        ServerTool(
            "tasks_create",
            "Adds a task to the employee's own task list (title, optional detail, due date YYYY-MM-DD, priority).",
            TodoCreateArgs,
            ActionClass.WRITE,
            Risk.LOW,
            _todo_create,
        ),
        ServerTool(
            "tasks_list",
            "Lists the employee's own tasks (open by default), soonest due first.",
            TodoListArgs,
            ActionClass.READ,
            Risk.LOW,
            _todo_list,
        ),
        ServerTool(
            "documents_generate",
            "Creates a real file (docx, xlsx, pptx, pdf, md, csv or txt) from a title and sections with text, "
            "bullets and tables; the file is checked by opening it again. documentId makes a new version.",
            DocumentSpec,
            ActionClass.WRITE,
            Risk.LOW,
            _documents_generate,
            timeout_s=60.0,
        ),
        # Integrations of the target product: listed, never faked (Bloque E connects them).
        ServerTool(
            "jira_search",
            "Searches the employee's Jira (JQL) and returns key, summary, status, assignee, priority and link.",
            JiraSearchArgs,
            ActionClass.READ,
            Risk.LOW,
            _jira_search,
            timeout_s=60.0,
            needs="jira",
        ),
        ServerTool(
            "jira_create_issue",
            "Creates a Jira issue in a project (after the employee approves it).",
            JiraCreateArgs,
            ActionClass.EXTERNAL_SIDE_EFFECT,
            Risk.HIGH,
            _jira_create,
            timeout_s=60.0,
            needs="jira",
            approval=True,
        ),
        ServerTool(
            "email_create_draft",
            "Creates an email draft (not sent).",
            IntegrationArgs,
            ActionClass.WRITE,
            Risk.MEDIUM,
            _unavailable("email"),
            needs="email",
        ),
        ServerTool(
            "email_send",
            "Sends an email.",
            IntegrationArgs,
            ActionClass.EXTERNAL_SIDE_EFFECT,
            Risk.HIGH,
            _unavailable("email"),
            needs="email",
            approval=True,
        ),
        ServerTool(
            "calendar_list",
            "Lists calendar events.",
            IntegrationArgs,
            ActionClass.READ,
            Risk.LOW,
            _unavailable("calendar"),
            needs="calendar",
        ),
    )
}


def available(tool: ServerTool, integrations: frozenset[str] = frozenset()) -> bool:
    return tool.needs is None or tool.needs in integrations


def offered(disabled: set[str] | frozenset[str], integrations: frozenset[str] = frozenset()) -> list[ServerTool]:
    """What a chat may call: available, and not turned off by the department (`disabledAgents`)."""
    return [t for t in TOOLS.values() if available(t, integrations) and t.name not in disabled]
