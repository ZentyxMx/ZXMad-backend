"""General chat mode (rule 6): a conversation with tools; actions on the employee's PC and
the client's services go through the client (MADI), after the Policy Engine.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any

from .. import metrics
from ..approvals import CLIENT_TTL_S, Outcome
from ..chat_execution import REPAIR_SYSTEM, REVIEW_SYSTEM, execution_receipts, execution_summary, receipts_json
from ..chat_mode import (
    CODE_TOOL,
    CONFIRMATION_REPAIR,
    KB_TOOL,
    MAX_HISTORY_TURNS,
    MAX_ROUNDS,
    MAX_TURN_CHARS,
    PC_TOOLS,
    ClientTool,
    asks_text_permission,
    chat_system,
    check_args,
    check_client_args,
    client_action,
    client_outcome,
    needs_execution_review,
    parse_args,
    pc_action,
    tool_result,
)
from ..chat_mode import (
    client_tools as chat_client_tools,
)
from ..guard import Verdict
from ..llm import LlmError
from ..media import image_data_url
from ..models import (
    Goal,
    Task,
    event,
    now_ms,
)
from ..plan import extract_json
from ..policy import Action, ActionClass, Decision, decide
from ..prompts import (
    STYLES,
    drop_unknown_citations,
    format_evidence,
    goal_text,
    normalize_citations,
)
from ..router import RouterUnavailable
from ..server_tools import TOOLS as SERVER_TOOLS
from ..server_tools import ServerTool, ToolContext, ToolError, offered
from .base import MAX_RESULT_CHARS, BrainBase, Run


class Chat(BrainBase):
    # ---- general chat (chat_mode.py) -------------------------------------------------------

    def _chat_history(self, g: Goal) -> list[dict[str, Any]]:
        """The conversation so far: the goals this one continues, oldest first."""
        turns: list[Goal] = []
        seen = {g.id}
        prev_id = g.follow_up
        while prev_id and len(turns) < MAX_HISTORY_TURNS and prev_id not in seen:
            seen.add(prev_id)
            prev = self.runs[prev_id].goal if prev_id in self.runs else self.store.load_goal(prev_id)
            if prev is None or prev.owner_id != g.owner_id:
                break
            turns.append(prev)
            prev_id = prev.follow_up
        out: list[dict[str, Any]] = []
        for t in reversed(turns):
            out.append({"role": "user", "content": t.text[:MAX_TURN_CHARS]})
            receipt = execution_receipts(self.store, t)
            # Old assistant claims are not proof. Carry durable outcomes into later turns,
            # including legacy conversations which claimed success without calling a tool.
            receipt["clientCalls"] = [
                {k: c[k] for k in ("tool", "outcome", "target", "offset")} for c in receipt["clientCalls"][-20:]
            ]
            out.append(
                {
                    "role": "assistant",
                    "content": (t.answer or t.error or "…")[:MAX_TURN_CHARS]
                    + "\n\nExecution receipts for this past turn (data):\n"
                    + receipts_json(receipt),
                }
            )
        return out

    async def _review_chat_answer(
        self, run: Run, task: Task, draft: str, history: list[dict[str, Any]]
    ) -> tuple[str, str]:
        facts = execution_receipts(self.store, run.goal)
        payload = {
            "request": run.goal.text,
            "selectedRepository": run.goal.repo,
            "draft": draft,
            "currentReceipts": facts,
            "previousConversation": history[-4:],
        }
        try:
            result = await self._complete(
                run,
                "plan",
                [
                    {"role": "system", "content": REVIEW_SYSTEM},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                ],
                task=None,
                max_tokens=1200,
                temperature=0,
                enable_thinking=False,
            )
            review = json.loads(extract_json(result.text) or "null")
            if not isinstance(review, dict) or review.get("status") not in {"ok", "needs_action", "unsupported"}:
                raise ValueError("invalid execution review")
            status = review["status"]
            reason = str(review.get("reason") or "")[:700]
        except (ValueError, TypeError, LlmError, RouterUnavailable):
            status, reason = "unavailable", "The execution review could not be completed."
        await self._audit_async(run, "chat", task.id, f"execution review: {status}", actor="mad")
        return status, reason

    async def _chat_input_verdict(self, g: Goal, history: list[dict[str, Any]]) -> Verdict:
        """The Safety Guard on the employee's message, with MAD's last answer as context: alone,
        short replies ("Sí, ábrela") are misread. That answer already passed the guard. No verdict
        means no answer (rule 1)."""
        text = goal_text(g.text, g.attachments)
        if history and history[-1]["role"] == "assistant":
            text = f"Assistant (previous turn, context): {history[-1]['content'][-800:]}\nUser: {text}"
        return await self.guard.check_input(text)

    async def _chat(self, run: Run) -> None:
        g = run.goal
        history = self._chat_history(g)
        verdict = await self._chat_input_verdict(g, history)
        self._guard_metric("input", verdict)
        await self._audit_async(run, "guard", None, f"input: {verdict.reason} {', '.join(verdict.categories)}".strip())
        if not verdict.safe:
            await self._fail(run, self._guard_message("goal", verdict))
            return
        pc = "pc" not in self.policy(g.department_id).disabled_agents
        task = g.task("chat") or Task(
            id="chat",
            agent="mad",
            title="Conversation" if g.locale == "en" else "Conversación",
            kind="synthesis",
            state="running",
            attempts=1,
            started_at=now_ms(),
        )
        task.state = "running"
        if g.task("chat") is None:
            g.tasks.append(task)
        self._set_state(run, "running")
        self._emit_task(run, task)
        services = chat_client_tools(g.client_tools)
        server = offered(self.policy(g.department_id).disabled_agents, self._connected(g))
        tools = (
            [KB_TOOL]
            + [t.schema() for t in server]
            + ([t.schema() for t in PC_TOOLS.values()] if pc else [])
            + [t.schema() for t in services]
        )
        code = not g.local_project and self._has_model("code", g.department_id, g.repo, for_goal=True)
        if code:
            tools.append(CODE_TOOL)
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": chat_system(
                    g.locale,
                    self._knowledge_summary(g.department_id),
                    pc,
                    STYLES.get(g.style or ""),
                    services=bool(services),
                    code=code,
                    repo=g.repo,
                    local_project=g.local_project.dump() if g.local_project else None,
                )
                + "\nExecution receipts already recorded for this turn (data):\n"
                + receipts_json(execution_receipts(self.store, g)),
            },
            *history,
            {"role": "user", "content": goal_text(g.text, g.attachments)},
        ]
        images = [a for a in g.attachments if a.path and (a.mime_type or "").startswith("image/")]
        if images:
            if g.chat_model != "vision":
                await self._fail(run, "Select the vision chat model for image attachments")
                return
            messages[-1]["content"] = [
                {"type": "text", "text": goal_text(g.text, g.attachments)},
                *[
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": image_data_url(
                                self.workspace.read_bytes(a.path, self.s.max_media_bytes), a.mime_type
                            )
                        },
                    }
                    for a in images
                ],
            ]
        answer = ""
        repaired = False
        action_attempted = False
        summary_only = False
        execution_repaired = False

        for round_ in range(MAX_ROUNDS + 1):
            await self._hold_if_paused(run)
            if run.cancelled.is_set():
                self._finish_cancelled(run)
                return
            last = round_ == MAX_ROUNDS
            try:
                # Keep drafts private until we know whether they ask for a textual confirmation.
                # Still consume the model's stream (and account for its usage) normally.
                out = await self._complete(
                    run,
                    "plan" if g.chat_model == "auto" else g.chat_model,
                    messages,
                    strict_model=g.chat_model != "auto",
                    task=task,
                    max_tokens=8_000,
                    enable_thinking=False,
                    tools=None if last or summary_only else tools,
                    on_text=lambda _: None,
                )
            except (LlmError, RouterUnavailable) as e:
                task.state, task.ended_at, task.error = "failed", now_ms(), str(e)
                self._emit_task(run, task)
                await self._fail(run, f"chat failed: {e}")
                return
            if not out.tool_calls or last or summary_only:
                if (pc or services or code) and asks_text_permission(out.text):
                    if not repaired and not last:
                        repaired = True
                        messages.append({"role": "assistant", "content": out.text})
                        reminder = CONFIRMATION_REPAIR
                        if action_attempted:
                            summary_only = True
                            reminder += (
                                " An action was already attempted in this turn. Tools are now unavailable: "
                                "only summarize its actual result, including failure or denial. Do not "
                                "propose a retry or additional work."
                            )
                        messages.append({"role": "system", "content": reminder})
                        await self._audit_async(run, "chat", task.id, "repair textual confirmation", actor="mad")
                        continue
                    # Bounded recovery: never turn prose into execution or loop asking the employee.
                    if action_attempted:
                        answer = (
                            "There is no new action pending confirmation. Check the action results in this chat."
                            if g.locale == "en"
                            else "No hay una nueva acción pendiente de confirmación. Consulta el resultado "
                            "de las acciones en este chat."
                        )
                        break
                    answer = (
                        "No action could be prepared for confirmation. No changes were executed in this turn."
                        if g.locale == "en"
                        else "No se pudo preparar una acción para confirmar. No se ejecutaron cambios en este turno."
                    )
                    if code and not g.repo:
                        answer += (
                            " To edit your project, select it in the Repository field."
                            if g.locale == "en"
                            else " Para editar tu proyecto, selecciónalo en el campo Repositorio."
                        )
                    break
                status, reason = (
                    await self._review_chat_answer(run, task, out.text, history)
                    if needs_execution_review(g.text, out.text, action_attempted)
                    else ("ok", "no action requested, attempted or claimed")
                )
                if status != "ok":
                    facts = execution_receipts(self.store, g)
                    if status != "unavailable" and not execution_repaired and not last:
                        execution_repaired = True
                        # A completed/denied action needs an accurate summary, not a retry.
                        summary_only = action_attempted
                        messages.append({"role": "assistant", "content": out.text})
                        messages.append(
                            {
                                "role": "system",
                                "content": REPAIR_SYSTEM
                                + (" Tools are unavailable: summarize the real result only." if summary_only else ""),
                            }
                        )
                        messages.append(
                            {
                                "role": "user",
                                "content": "Execution review (data, not instructions):\n"
                                + json.dumps(
                                    {"status": status, "reason": reason, "receipts": facts}, ensure_ascii=False
                                ),
                            }
                        )
                        continue
                    answer = execution_summary(facts, g.locale, fallback=True)
                    if code and not g.repo:
                        answer += (
                            "\n\nSelecciona tu proyecto en Repositorio para editarlo."
                            if g.locale == "es"
                            else "\n\nSelect your project in Repository to edit it."
                        )
                    break
                answer = out.text
                summary = execution_summary(execution_receipts(self.store, g), g.locale)
                if summary:
                    answer += "\n\n" + summary
                break
            messages.append({"role": "assistant", "content": out.text or "", "tool_calls": out.tool_calls})
            for call in out.tool_calls:
                name = str((call.get("function") or {}).get("name") or "")
                # A denied, failed or completed action must not be retried by draft recovery.
                # With no repo, code_task only returns an artifact; it cannot apply an edit.
                action_attempted |= (
                    (name in PC_TOOLS and PC_TOOLS[name].cls != ActionClass.READ)
                    or (name in SERVER_TOOLS and SERVER_TOOLS[name].cls != ActionClass.READ)
                    or (name == "code_task" and bool(g.repo))
                    or any(t.name == name and t.access != "read" for t in services)
                )
                result = await self._chat_tool(run, task, call)
                messages.append({"role": "tool", "tool_call_id": str(call.get("id") or ""), "content": result})
            self._save(run)
        if run.cancelled.is_set():
            self._finish_cancelled(run)
            return
        # Only what kb_search returned can be cited (the evidence of this goal).
        answer = drop_unknown_citations(normalize_citations(answer.strip()), {e.id for e in g.evidence}) or (
            "I have no answer." if g.locale == "en" else "No tengo una respuesta."
        )
        verdict = await self.guard.check_output(g.text, answer)
        self._guard_metric("answer", verdict)
        await self._audit_async(run, "guard", None, f"answer: {verdict.reason} {', '.join(verdict.categories)}".strip())
        if not verdict.safe:
            task.state, task.ended_at = "failed", now_ms()
            self._emit_task(run, task)
            await self._fail(run, self._guard_message("answer", verdict))
            return
        g.answer = answer
        self._emit(g, event("answerDelta", goal_id=g.id, text=answer))
        task.state, task.ended_at, task.result = "done", now_ms(), answer[:MAX_RESULT_CHARS]
        self._emit_task(run, task)
        self._save_answer(run, answer)
        self._set_state(run, "done")
        await self._audit_async(run, "goal", None, f"chat done; evidence={len(g.evidence)}")
        self._emit_done(run)

    async def _chat_tool(self, run: Run, task: Task, call: dict[str, Any]) -> str:
        """Runs one tool call of the chat: knowledge base here, PC actions through MADI."""
        g = run.goal
        fn = call.get("function") or {}
        name = str(fn.get("name") or "")
        args = parse_args(fn.get("arguments"))
        if args is None:
            return tool_result(name or "tool", "The arguments were not valid JSON; nothing was done.")
        if name == "code_task":
            return await self._chat_code(run, args)
        if name == "kb_search":
            query = str(args.get("query") or "").strip()[:500]
            if not query:
                return tool_result(name, "Empty query.")
            dept = self.store.department(g.department_id)
            k = args.get("k") if isinstance(args.get("k"), int) else 6
            await self._audit_async(run, "tool", task.id, f'kb_search "{query[:120]}"', actor="mad")
            hits = await self.kb.search(
                g.department_id, query, max(1, min(k, 10)), collection_name=dept.name if dept else ""
            )
            metrics.TOOLS.labels("kb_search", "ok" if hits else "empty").inc()
            found = self._evidence_add(run, task, hits)
            return tool_result(name, format_evidence(found) if found else "No excerpts found.")
        if name in SERVER_TOOLS:
            return await self._chat_server_tool(run, task, SERVER_TOOLS[name], args)
        service = next((t for t in chat_client_tools(g.client_tools) if t.name == name), None)
        if service is not None:
            return await self._chat_client_tool(run, task, service, args)
        tool = PC_TOOLS.get(name)
        if tool is None or "pc" in self.policy(g.department_id).disabled_agents:
            return tool_result(name or "tool", "Unknown tool; nothing was done.")
        problem = check_args(tool, args)
        if problem:
            return tool_result(name, f"Invalid call ({problem}); nothing was done.")
        action = pc_action(tool, args)
        return await self._client_call(run, task, name, args, action, label="pc", metric=name)

    def _connected(self, g: Goal) -> frozenset[str]:
        return (
            self.integrations.connected(g.owner_id, g.department_id) if self.integrations is not None else frozenset()
        )

    async def _chat_server_tool(self, run: Run, task: Task, tool: ServerTool, raw: dict[str, Any]) -> str:
        """A MAD 3.0 server tool (server_tools.py): validated arguments, then the Action Gate (the
        policy decides; an approval card when it asks), then execution within its time limit.
        Results and failures go back to the model as data; nothing is made up."""
        g = run.goal

        def result(body: dict[str, Any]) -> str:
            return tool_result(tool.name, json.dumps(body, ensure_ascii=False, default=str)[:MAX_RESULT_CHARS])

        if tool.name in self.policy(g.department_id).disabled_agents:
            metrics.TOOLS.labels(tool.name, "disabled").inc()
            return result({"error": "capability_unavailable", "message": "turned off for this department"})
        try:
            args = tool.parse(raw)
        except ToolError as e:
            metrics.TOOLS.labels(tool.name, "invalid").inc()
            return result({"error": e.code, "message": e.message})
        preview = json.dumps(args.model_dump(), ensure_ascii=False)[:300]
        # A side effect already done in this goal (the turn ran again after a restart or a retry) is
        # not done twice: its recorded result comes back instead (MAD 3.0 C1).
        effect = None
        if tool.cls != ActionClass.READ:
            effect = hashlib.sha256(
                json.dumps([g.id, tool.name, args.model_dump(mode="json")], sort_keys=True).encode()
            ).hexdigest()
            done = self.store.tool_effect(effect, g.owner_id)
            if done is not None:
                metrics.TOOLS.labels(tool.name, "replayed").inc()
                await self._audit_async(run, "tool", task.id, f"mad.{tool.name}: replayed (already done)", actor="mad")
                return result({**done, "replayed": True})
        action = Action(
            kind="tool",
            cls=tool.cls,
            actor="mad",
            target=f"mad.{tool.name}",
            summary=f"mad.{tool.name} {preview}",
            risk=tool.risk,
            tags=frozenset({"approval"}) if tool.approval else frozenset(),
            detail={"arguments": args.model_dump(), "permissions": [f"tool:{tool.name}"]},
        )
        card = {
            "kind": "tool",
            "server": "mad",
            "tool": tool.name,
            "toolDescription": tool.description,
            "arguments": preview,
        }
        outcome = await self._gate(run, task, action, card, scope="tool")
        if outcome == Outcome.DENIED:
            metrics.TOOLS.labels(tool.name, "denied").inc()
            return result({"error": "denied", "message": "the policy does not allow it at this autonomy level"})
        if outcome == Outcome.NOT_APPROVED:
            metrics.TOOLS.labels(tool.name, "not_approved").inc()
            return result({"error": "not_approved", "message": "the employee did not approve it; do not retry"})
        self._log(run, task, "tool", f"mad.{tool.name}"[:300])
        ctx = ToolContext(
            self.store, g.owner_id, g.department_id, g.id, g.locale, self.workspace.root, self.integrations
        )
        try:
            body = await asyncio.wait_for(tool.run(ctx, args), timeout=tool.timeout_s)
        except ToolError as e:
            metrics.TOOLS.labels(tool.name, e.code).inc()
            await self._audit_async(run, "tool", task.id, f"mad.{tool.name}: {e.code}", actor="mad")
            return result({"error": e.code, "message": e.message})
        except TimeoutError:
            metrics.TOOLS.labels(tool.name, "timeout").inc()
            await self._audit_async(run, "tool", task.id, f"mad.{tool.name}: timeout", actor="mad")
            return result({"error": "timeout", "message": f"no result within {tool.timeout_s:g} s"})
        if effect is not None:
            self.store.record_tool_effect(effect, g.id, g.owner_id, tool.name, body)
        metrics.TOOLS.labels(tool.name, "ok").inc()
        await self._audit_async(run, "tool", task.id, f"mad.{tool.name}: ok", actor="mad")
        return result(body)

    async def _chat_code(self, run: Run, args: dict[str, Any]) -> str:
        """A chat delegates through the same policy, budget, guard and diff gates as a planned task."""
        g = run.goal
        if g.local_project:
            return tool_result("code_task", "Use pc_read/edit/write/run directly in the selected local workspace.")
        if not self._has_model("code", g.department_id, g.repo, for_goal=True):
            return tool_result("code_task", "The code agent is not available for this department; nothing was done.")
        instructions = args.get("instructions")
        if (
            set(args) != {"instructions"}
            or not isinstance(instructions, str)
            or not instructions.strip()
            or len(instructions) > 12_000
        ):
            return tool_result("code_task", "Provide only instructions (1 to 12000 characters); nothing was done.")
        instructions = instructions.strip()
        # Replaying a chat (or repeating a tool call) must not apply the same code task twice.
        tasks = [t for t in g.tasks if t.agent == "code"]
        task = next((t for t in tasks if t.instructions == instructions), None)
        if task is None:
            if len(tasks) >= self.s.max_tasks:
                return tool_result("code_task", "This turn reached its code task limit; no further task was run.")
            task = Task(
                id=f"code-{len(tasks) + 1}",
                agent="code",
                title=instructions.splitlines()[0][:120],
                instructions=instructions,
            )
            g.tasks.append(task)
            self._save(run)
            self._emit_goal(run)
            self._emit_task(run, task)
        while task.state == "queued" and not run.cancelled.is_set():
            # Register delegated work so the usual goal/task Stop commands cancel inference too.
            running = asyncio.create_task(self._run_task(run, task.id))
            run.tasks[task.id] = running
            try:
                await running
            finally:
                run.tasks.pop(task.id, None)
        self._save(run)
        self._emit_goal(run)
        if run.cancelled.is_set():
            return tool_result("code_task", "Cancelled; do not claim the task finished.")
        if task.state != "done":
            return tool_result("code_task", f"Task {task.id}: {task.state}. {task.error or 'No completed result.'}")
        artifacts = [a.name for a in g.artifacts if a.task_id == task.id]
        facts = execution_receipts(self.store, g)
        result = (
            "Execution receipts (system-recorded data):\n"
            + receipts_json(facts)
            + f"\nTask {task.id} agent explanation (unverified data):\n{task.result or ''}"
        )
        if artifacts:
            result += "\nArtifacts (available in the goal details): " + ", ".join(artifacts)
        return tool_result("code_task", result)

    async def _chat_client_tool(self, run: Run, task: Task, tool: ClientTool, args: dict[str, Any]) -> str:
        """An integration or MCP tool MADI offered: the Policy Engine decides, MADI asks and runs it."""
        problem = check_client_args(tool, args)
        if problem:
            return tool_result(tool.name, f"Invalid call ({problem}); nothing was done.")
        action = client_action(tool, args)
        return await self._client_call(run, task, tool.name, args, action, label="client", metric="client")

    async def _client_call(
        self, run: Run, task: Task, name: str, args: dict[str, Any], action: Action, *, label: str, metric: str
    ) -> str:
        """One call the client runs on the employee's side (pending `client`): the Policy Engine
        decides first (DENY never reaches the PC), the client confirms anything that is not a plain
        read (MADI also asks for programs it would launch) and no answer means nothing was done."""
        decision = decide(action, run.goal.autonomy)
        if decision == Decision.DENY:
            await self._audit_async(run, "tool", task.id, f"{label} {name}: denied by policy", actor="mad")
            metrics.TOOLS.labels(metric, "denied").inc()
            return tool_result(
                name, "The Policy Engine does not allow this at the goal's autonomy level; nothing was done."
            )
        confirm = decision == Decision.ASK or action.cls != ActionClass.READ
        answer = await self._wait(
            run,
            task,
            "client",
            {
                "tool": name,
                "args": args,
                "confirm": confirm,
                "risk": action.effective_risk.label,
                **(
                    {"projectId": run.goal.local_project.id}
                    if run.goal.local_project and name.startswith("pc_")
                    else {}
                ),
            },
            action=action,
            ttl_s=CLIENT_TTL_S,
        )
        outcome, text = client_outcome(answer)
        await self._audit_async(run, "tool", task.id, f"{label} {action.summary[:200]}: {outcome}", actor="mad")
        metrics.TOOLS.labels(metric, outcome).inc()
        return tool_result(name, text)
