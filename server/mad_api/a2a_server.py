"""MAD as an A2A agent (phase 11.6), protocol v1.0 (JSON-RPC binding). Shapes checked against
the official `a2a-sdk` 1.2.2 (2026-10-07).

- `GET /.well-known/agent-card.json` (public): the Agent Card.
- `POST /a2a`: JSON-RPC 2.0 with `SendMessage`, `SendStreamingMessage` (SSE), `GetTask`,
  `ListTasks`, `CancelTask` and `SubscribeToTask` (SSE). Push notifications and the extended
  card are not supported.

A remote agent authenticates like an MCP client (a scoped `mcp_` token or an employee token)
and acts as that employee: same policy, budgets and audit, with `a2a` as the goal's origin.
**A remote agent never approves anything**: approvals stay with the employee (MADI, MCP
`mad.approve`); while one is open the task is `TASK_STATE_INPUT_REQUIRED`. A remote message
with the `taskId` of a goal waiting for a question answers that question.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .documents import DocumentError, decode
from .models import Attachment, Goal

PROTOCOL = "1.0"
TERMINAL = {"done", "failed", "cancelled"}
STATES = {
    "planning": "TASK_STATE_SUBMITTED",
    "proposed": "TASK_STATE_INPUT_REQUIRED",
    "running": "TASK_STATE_WORKING",
    "synthesizing": "TASK_STATE_WORKING",
    "verifying": "TASK_STATE_WORKING",
    "paused": "TASK_STATE_INPUT_REQUIRED",
    "done": "TASK_STATE_COMPLETED",
    "failed": "TASK_STATE_FAILED",
    "cancelled": "TASK_STATE_CANCELED",
}
# JSON-RPC error codes of A2A.
TASK_NOT_FOUND = -32001
TASK_NOT_CANCELABLE = -32002
PUSH_NOT_SUPPORTED = -32003
UNSUPPORTED_OPERATION = -32004
CONTENT_TYPE_NOT_SUPPORTED = -32005
MAX_WAIT_S = 120


class RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def agent_card(base_url: str, version: str, skills: list[dict[str, Any]], streaming: bool = True) -> dict[str, Any]:
    return {
        "name": "MAD",
        "description": (
            "The organization's multi-agent system: plans goals as task graphs, runs specialist agents over the "
            "department's knowledge base and answers with citations verified against the evidence. Critical "
            "actions always wait for the employee's approval."
        ),
        "supportedInterfaces": [{"url": f"{base_url}/a2a", "protocolBinding": "JSONRPC", "protocolVersion": PROTOCOL}],
        "version": version,
        "capabilities": {"streaming": streaming, "pushNotifications": False, "extendedAgentCard": False},
        "securitySchemes": {
            "bearer": {
                "httpAuthSecurityScheme": {
                    "scheme": "Bearer",
                    "description": "A MAD token: a scoped mcp_ token (POST /v1/tokens) or an employee token.",
                }
            }
        },
        "securityRequirements": [{"schemes": {"bearer": {"list": []}}}],
        "defaultInputModes": ["text/plain", "application/json", "application/pdf", "image/png", "image/jpeg"],
        "defaultOutputModes": ["text/plain", "text/markdown", "application/json"],
        "skills": skills,
    }


def skills_for(brain: Any) -> list[dict[str, Any]]:
    skills = [
        {
            "id": "research",
            "name": "Research with citations",
            "description": "Answers a question from the department's knowledge base with verified [S#] citations.",
            "tags": ["rag", "research", "citations"],
            "examples": ["¿Cuál es la política de viáticos?"],
        },
        {
            "id": "documents",
            "name": "Documents",
            "description": "Writes reports, guides and summaries grounded in the knowledge base.",
            "tags": ["documents", "writing"],
        },
    ]
    if brain.code is not None:
        skills.append(
            {
                "id": "code",
                "name": "Code changes",
                "description": "Edits a repository of the organization, runs its tests; the diff needs approval.",
                "tags": ["code", "tests"],
            }
        )
    if brain.media is not None:
        skills.append(
            {
                "id": "media",
                "name": "Images and video",
                "description": "Generates images and short videos.",
                "tags": ["image", "video"],
                "outputModes": ["image/jpeg", "video/mp4"],
            }
        )
    return skills


def _text_part(text: str) -> dict[str, Any]:
    return {"text": text}


def task_view(brain: Any, goal: Goal, base_url: str, history: bool = False) -> dict[str, Any]:
    state = STATES.get(goal.state, "TASK_STATE_WORKING")
    status: dict[str, Any] = {"state": state, "timestamp": _iso(goal.updated_at)}
    note = None
    if goal.state == "done" and goal.answer:
        note = goal.answer
    elif goal.state == "failed":
        note = goal.error or "failed"
    elif goal.state == "paused" or goal.state == "proposed":
        pending = brain.pending_of_goal(goal.owner_id, goal.id)
        questions = [p for p in brain.store.pending_of(goal.owner_id) if p.goal_id == goal.id and p.kind == "question"]
        if questions:
            note = f"Question (answer with a message on this taskId): {questions[0].view.get('text', '')}"
        elif pending:
            note = "Waiting for the employee's approval in MADI: " + "; ".join(
                str(p.get("action") or p.get("kind")) for p in pending
            )
        else:
            note = "Waiting for the employee."
    if note:
        status["message"] = {
            "messageId": f"{goal.id}-status",
            "contextId": goal.context_id or goal.id,
            "taskId": goal.id,
            "role": "ROLE_AGENT",
            "parts": [_text_part(note)],
        }
    artifacts: list[dict[str, Any]] = []
    if goal.answer:
        parts: list[dict[str, Any]] = [_text_part(goal.answer)]
        if goal.evidence:
            parts.append(
                {
                    "data": {
                        "evidence": [
                            {"id": e.id, "source": e.source, "lines": [e.start_line, e.end_line], "excerpt": e.excerpt}
                            for e in goal.evidence
                        ],
                        "verification": goal.verification.dump() if goal.verification else None,
                    },
                    "mediaType": "application/json",
                }
            )
        artifacts.append({"artifactId": f"{goal.id}-answer", "name": "answer", "parts": parts})
    for a in goal.artifacts:
        if a.kind in ("image", "video"):
            part = {
                "url": f"{base_url}/v1/goals/{goal.id}/artifacts/{a.id}/content",
                "mediaType": a.mime_type,
                "filename": a.name,
            }
        else:
            part = {
                "url": f"{base_url}/v1/goals/{goal.id}/artifacts/{a.id}",
                "mediaType": "application/json",
                "filename": a.name,
            }
        artifacts.append({"artifactId": a.id, "name": a.name, "parts": [part]})
    out: dict[str, Any] = {
        "id": goal.id,
        "contextId": goal.context_id or goal.id,
        "status": status,
        "artifacts": artifacts,
        "metadata": {"plan": goal.plan_summary, "tasks": len([t for t in goal.tasks if t.kind == "planned"])},
    }
    if history:
        out["history"] = [
            {
                "messageId": f"{goal.id}-request",
                "contextId": goal.context_id or goal.id,
                "taskId": goal.id,
                "role": "ROLE_USER",
                "parts": [_text_part(goal.text)],
            }
        ]
    return out


def _iso(ms: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ms / 1000)) + f".{ms % 1000:03d}Z"


def message_to_goal(message: dict[str, Any]) -> tuple[str, list[Attachment]]:
    """The goal text and attachments of an A2A message. Remote URLs are never fetched (the
    network seal): send files inline as `raw`."""
    texts: list[str] = []
    attachments: list[Attachment] = []
    for n, part in enumerate(message.get("parts") or [], start=1):
        if not isinstance(part, dict):
            raise RpcError(-32602, "invalid part")
        if "text" in part:
            texts.append(str(part["text"]))
        elif "data" in part:
            attachments.append(
                Attachment(name=f"data-{n}.json", text=json.dumps(part["data"], ensure_ascii=False)[:200_000])
            )
        elif "raw" in part:
            name = str(part.get("filename") or f"file-{n}")
            try:
                decode(part["raw"], part.get("mediaType"))
            except DocumentError as e:
                raise RpcError(CONTENT_TYPE_NOT_SUPPORTED, f"{name}: {e}") from e
            attachments.append(Attachment(name=name, data=part["raw"], mime_type=part.get("mediaType")))
        elif "url" in part:
            raise RpcError(CONTENT_TYPE_NOT_SUPPORTED, "URL parts are not fetched; send the file inline as raw")
    text = "\n\n".join(t for t in texts if t.strip())
    if not text:
        raise RpcError(-32602, "the message needs a text part")
    return text, attachments


def build_router(
    svc: Callable[[], Any], resolve: Callable[[str], Any], base_url: Callable[[Request], str]
) -> APIRouter:
    router = APIRouter()

    @router.get("/.well-known/agent-card.json")
    async def card(request: Request) -> JSONResponse:
        s = svc()
        return JSONResponse(agent_card(base_url(request), s.app_version, skills_for(s.brain)))

    def ok(rid: Any, result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": rid, "result": result}

    def err(rid: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}

    def need(principal: Any, scope: str) -> None:
        if scope not in principal.scopes:
            raise RpcError(-32600, f"this token lacks the scope {scope}")

    def goal_of(principal: Any, task_id: str) -> Goal:
        from .brain import GoalError

        try:
            goal = svc().brain.goal(principal.employee, str(task_id))
        except GoalError as e:
            raise RpcError(TASK_NOT_FOUND, "task not found") from e
        return goal

    async def wait(principal: Any, goal_id: str, seconds: float) -> Goal:
        deadline = time.monotonic() + seconds
        goal = goal_of(principal, goal_id)
        while goal.state not in TERMINAL | {"paused", "proposed"} and time.monotonic() < deadline:
            await asyncio.sleep(0.25)
            goal = goal_of(principal, goal_id)
        return goal

    async def send(principal: Any, params: dict[str, Any]) -> Goal:
        brain = svc().brain
        message = params.get("message") or {}
        if message.get("role") not in (None, "ROLE_USER"):
            raise RpcError(-32602, "messages to MAD come from ROLE_USER")
        task_id = message.get("taskId")
        if task_id:
            # A follow-up on an existing task answers its open question (never an approval).
            need(principal, "mad:execute")
            goal = goal_of(principal, task_id)
            text, _ = message_to_goal(message)
            question = next(
                (p for p in brain.store.pending_of(goal.owner_id) if p.goal_id == goal.id and p.kind == "question"),
                None,
            )
            if question is None:
                raise RpcError(UNSUPPORTED_OPERATION, "this task is not waiting for an answer")
            if not brain.answer(principal.employee, question.id, text, ("question",)):
                raise RpcError(UNSUPPORTED_OPERATION, "the question is no longer waiting for an answer")
            brain.store.audit(
                goal.id,
                principal.employee.id,
                "a2a",
                None,
                "question answered by the remote agent",
                actor="a2a",
                department_id=goal.department_id,
            )
            return goal
        need(principal, "mad:execute")
        text, attachments = message_to_goal(message)
        try:
            gid = await brain.submit(
                principal.employee,
                text,
                attachments,
                "assistant",
                "es",
                None,
                None,
                origin="a2a",
                context_id=str(message.get("contextId") or "") or None,
            )
        except Exception as e:
            from .brain import GoalError

            if isinstance(e, GoalError):
                raise RpcError(-32602, str(e)) from e
            raise
        return goal_of(principal, gid)

    async def stream_task(
        principal: Any, rid: Any, goal_id: str, q: Any, request: Request, base: str
    ) -> AsyncIterator[str]:
        """SSE: the task, then artifact and status updates until it ends or needs input. The
        subscription `q` is opened before the goal starts, so no update is missed; the final
        state is always sent."""
        bus = svc().bus
        brain = svc().brain

        def frame(result: dict[str, Any]) -> str:
            return f"data: {json.dumps(ok(rid, result), ensure_ascii=False)}\n\n"

        try:
            goal = goal_of(principal, goal_id)
            yield frame({"task": task_view(brain, goal, base)})
            sent = {a.id for a in goal.artifacts}
            last_state = goal.state
            while True:
                if goal.state in TERMINAL or goal.state in ("paused", "proposed"):
                    break
                if await request.is_disconnected():
                    return
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=5)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    ev = {}
                if ev and ev.get("goalId", (ev.get("goal") or {}).get("id")) != goal_id:
                    continue
                goal = goal_of(principal, goal_id)
                view = task_view(brain, goal, base)
                for a in view["artifacts"]:
                    if a["artifactId"] not in sent and a["artifactId"] != f"{goal_id}-answer":
                        sent.add(a["artifactId"])
                        update = {"taskId": goal_id, "contextId": view["contextId"], "artifact": a, "lastChunk": True}
                        yield frame({"artifactUpdate": update})
                if goal.state != last_state and goal.state not in TERMINAL:
                    last_state = goal.state
                    yield frame(
                        {"statusUpdate": {"taskId": goal_id, "contextId": view["contextId"], "status": view["status"]}}
                    )
            view = task_view(brain, goal, base)
            if goal.state in TERMINAL and goal.answer:
                answer = next(a for a in view["artifacts"] if a["artifactId"] == f"{goal_id}-answer")
                yield frame(
                    {
                        "artifactUpdate": {
                            "taskId": goal_id,
                            "contextId": view["contextId"],
                            "artifact": answer,
                            "lastChunk": True,
                        }
                    }
                )
            yield frame({"statusUpdate": {"taskId": goal_id, "contextId": view["contextId"], "status": view["status"]}})
        finally:
            await bus.close(principal.employee.id, q)

    @router.post("/a2a")
    async def rpc(
        request: Request, authorization: str = Header(default=""), a2a_version: str | None = Header(default=None)
    ) -> Any:
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse(err(None, -32700, "parse error"))
        rid = body.get("id") if isinstance(body, dict) else None
        if not isinstance(body, dict) or body.get("jsonrpc") != "2.0" or not isinstance(body.get("method"), str):
            return JSONResponse(err(rid, -32600, "invalid request"))
        if a2a_version and a2a_version.strip() != PROTOCOL:
            return JSONResponse(err(rid, -32600, f"MAD speaks A2A {PROTOCOL} only"))
        principal = resolve(authorization.removeprefix("Bearer ").strip()) if authorization else None
        if principal is None:
            return JSONResponse(err(rid, -32600, "invalid, expired or missing token"), status_code=401)
        method, params = body["method"], body.get("params") or {}
        base = base_url(request)
        brain = svc().brain
        try:
            if method == "SendMessage":
                goal = await send(principal, params)
                config = params.get("configuration") or {}
                if not config.get("returnImmediately"):
                    goal = await wait(principal, goal.id, MAX_WAIT_S)
                return JSONResponse(ok(rid, {"task": task_view(brain, goal, base)}))
            if method == "SendStreamingMessage":
                q = await svc().bus.open(principal.employee.id, None)
                try:
                    goal = await send(principal, params)
                except BaseException:
                    await svc().bus.close(principal.employee.id, q)
                    raise
                return StreamingResponse(
                    stream_task(principal, rid, goal.id, q, request, base),
                    media_type="text/event-stream",
                    headers={"Cache-Control": "no-cache"},
                )
            if method == "SubscribeToTask":
                need(principal, "mad:read")
                goal = goal_of(principal, params.get("id", ""))
                q = await svc().bus.open(principal.employee.id, None)
                return StreamingResponse(
                    stream_task(principal, rid, goal.id, q, request, base),
                    media_type="text/event-stream",
                    headers={"Cache-Control": "no-cache"},
                )
            if method == "GetTask":
                need(principal, "mad:read")
                goal = goal_of(principal, params.get("id", ""))
                return JSONResponse(ok(rid, task_view(brain, goal, base, history=bool(params.get("historyLength")))))
            if method == "ListTasks":
                need(principal, "mad:read")
                try:
                    size = max(1, min(int(params.get("pageSize") or 50), 100))
                    start = int(params.get("pageToken") or 0)
                except (TypeError, ValueError) as e:
                    raise RpcError(-32602, "pageSize and pageToken must be integers") from e
                if start < 0:
                    raise RpcError(-32602, "pageToken must not be negative")
                goals = [
                    g
                    for g in brain.store.goals_of(principal.employee.id)
                    if not params.get("contextId") or (g.context_id or g.id) == params["contextId"]
                ]
                if params.get("status"):
                    goals = [g for g in goals if STATES.get(g.state) == params["status"]]
                page = goals[start : start + size]
                result: dict[str, Any] = {
                    "tasks": [task_view(brain, g, base) for g in page],
                    "pageSize": size,
                    "totalSize": len(goals),
                }
                if start + size < len(goals):
                    result["nextPageToken"] = str(start + size)
                return JSONResponse(ok(rid, result))
            if method == "CancelTask":
                need(principal, "mad:cancel")
                goal = goal_of(principal, params.get("id", ""))
                if goal.state in TERMINAL:
                    raise RpcError(TASK_NOT_CANCELABLE, "the task already ended")
                brain.cancel_goal(principal.employee, goal.id)
                return JSONResponse(ok(rid, task_view(brain, goal_of(principal, goal.id), base)))
            if "PushNotification" in method:
                raise RpcError(PUSH_NOT_SUPPORTED, "push notifications are not supported")
            if method == "GetExtendedAgentCard":
                raise RpcError(UNSUPPORTED_OPERATION, "there is no extended agent card")
            return JSONResponse(err(rid, -32601, f"method not found: {method}"))
        except RpcError as e:
            return JSONResponse(err(rid, e.code, str(e)))

    _ = uuid
    return router
