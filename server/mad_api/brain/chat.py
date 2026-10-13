"""General chat mode (rule 6): a conversation with tools; actions on the employee's PC and
the client's services go through the client (MADI), after the Policy Engine.
"""

from __future__ import annotations

from typing import Any

from .. import metrics
from ..approvals import CLIENT_TTL_S
from ..chat_mode import (
    KB_TOOL,
    MAX_HISTORY_TURNS,
    MAX_ROUNDS,
    MAX_TURN_CHARS,
    PC_TOOLS,
    ClientTool,
    chat_system,
    check_args,
    check_client_args,
    client_action,
    client_outcome,
    parse_args,
    pc_action,
    tool_result,
)
from ..chat_mode import (
    client_tools as chat_client_tools,
)
from ..guard import Verdict
from ..llm import LlmError
from ..models import (
    Goal,
    Task,
    event,
    now_ms,
)
from ..policy import Action, ActionClass, Decision, decide
from ..prompts import (
    STYLES,
    drop_unknown_citations,
    format_evidence,
    goal_text,
    normalize_citations,
)
from ..router import RouterUnavailable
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
            out.append({"role": "assistant", "content": (t.answer or t.error or "…")[:MAX_TURN_CHARS]})
        return out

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
        task = Task(
            id="chat",
            agent="mad",
            title="Conversation" if g.locale == "en" else "Conversación",
            kind="synthesis",
            state="running",
            attempts=1,
            started_at=now_ms(),
        )
        g.tasks = [task]
        self._set_state(run, "running")
        self._emit_task(run, task)
        services = chat_client_tools(g.client_tools)
        tools = [KB_TOOL] + ([t.schema() for t in PC_TOOLS.values()] if pc else []) + [t.schema() for t in services]
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": chat_system(
                    g.locale,
                    self._knowledge_summary(g.department_id),
                    pc,
                    STYLES.get(g.style or ""),
                    services=bool(services),
                ),
            },
            *history,
            {"role": "user", "content": goal_text(g.text, g.attachments)},
        ]
        answer = ""
        streamed = {"any": False}

        def live(text: str) -> None:
            # The answer is written as it comes, like any chat (MADI shows it live).
            streamed["any"] = True
            self._emit(g, event("answerDelta", goal_id=g.id, text=text))

        for round_ in range(MAX_ROUNDS + 1):
            if run.cancelled.is_set():
                self._finish_cancelled(run)
                return
            last = round_ == MAX_ROUNDS
            try:
                out = await self._complete(
                    run,
                    "plan",
                    messages,
                    task=task,
                    max_tokens=8_000,
                    enable_thinking=False,
                    tools=None if last else tools,
                    on_text=live,
                )
            except (LlmError, RouterUnavailable) as e:
                task.state, task.ended_at, task.error = "failed", now_ms(), str(e)
                self._emit_task(run, task)
                await self._fail(run, f"chat failed: {e}")
                return
            if not out.tool_calls or last:
                answer = out.text
                break
            if out.text and streamed["any"]:
                live("\n\n")
            messages.append({"role": "assistant", "content": out.text or "", "tool_calls": out.tool_calls})
            for call in out.tool_calls:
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
            {"tool": name, "args": args, "confirm": confirm, "risk": action.effective_risk.label},
            action=action,
            ttl_s=CLIENT_TTL_S,
        )
        outcome, text = client_outcome(answer)
        await self._audit_async(run, "tool", task.id, f"{label} {action.summary[:200]}: {outcome}", actor="mad")
        metrics.TOOLS.labels(metric, outcome).inc()
        return tool_result(name, text)
