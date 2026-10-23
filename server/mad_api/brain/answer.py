"""Cited synthesis, Safety Guard on the answer, verification against the evidence with
correction rounds, and memory of verified answers.
"""

from __future__ import annotations

from typing import Any

from ..learning import answer_digest, learning_report
from ..llm import LlmError
from ..models import (
    Task,
    Verification,
    event,
    now_ms,
)
from ..prompts import (
    cited_ids,
    correction_user,
    goal_text,
    normalize_citations,
    parse_verification,
    synthesis_system,
    synthesis_user,
    verifier_system,
    verifier_user,
)
from ..router import RouterUnavailable
from ..store import Employee
from .base import MAX_RESULT_CHARS, BrainBase, GoalError, Run, log


class Answer(BrainBase):
    async def _finish(self, run: Run) -> None:
        g = run.goal
        g.verification, g.verification_answer_sha256 = None, None
        done = [t for t in g.tasks if t.kind == "planned" and t.state == "done"]
        if not done:
            reasons = "; ".join(f"{t.id}: {t.error}" for t in g.tasks if t.error)
            await self._fail(run, f"no task finished ({reasons})")
            return
        affordable = await self._ask_budget(run)
        if affordable:
            self._set_state(run, "synthesizing")
            synth = Task(
                id="synthesis",
                agent="mad",
                title="Final answer" if g.locale == "en" else "Respuesta final",
                depends_on=[t.id for t in g.tasks if t.kind == "planned"],
                kind="synthesis",
                state="running",
                attempts=1,
                started_at=now_ms(),
            )
            g.tasks = [t for t in g.tasks if t.id != "synthesis"] + [synth]
            self._emit_task(run, synth)
            planned = [t for t in g.tasks if t.kind == "planned"]
            messages = [
                {"role": "system", "content": synthesis_system(g.locale, g.style)},
                {
                    "role": "user",
                    "content": synthesis_user(
                        goal_text(g.text, g.attachments),
                        g.plan_summary,
                        planned,
                        g.evidence,
                        [a.name for a in g.artifacts],
                    ),
                },
            ]
            try:
                answer = await self._model(
                    run,
                    "plan",
                    messages,
                    task=synth,
                    max_tokens=16_000,
                    enable_thinking=True,
                )
            except (LlmError, RouterUnavailable) as e:
                synth.state, synth.ended_at, synth.error = "failed", now_ms(), str(e)
                self._emit_task(run, synth)
                await self._fail(run, f"synthesis failed: {e}")
                return
            synth.state, synth.ended_at, synth.result = "done", now_ms(), answer[:MAX_RESULT_CHARS]
            self._emit_task(run, synth)
        else:
            answer = "\n\n".join(f"## {t.title}\n\n{t.result or ''}" for t in done)

        answer = normalize_citations(answer)
        verdict = await self.guard.check_output(g.text, answer)
        self._guard_metric("answer", verdict)
        await self._audit_async(run, "guard", None, f"answer: {verdict.reason} {', '.join(verdict.categories)}".strip())
        if not verdict.safe:
            await self._fail(run, self._guard_message("answer", verdict))
            return
        g.answer = answer
        self._save_answer(run, answer)

        cited = cited_ids(answer)
        if affordable and cited and g.evidence and await self._ask_budget(run):
            v = await self._verify(run, answer, cited)
            rounds = 0
            while (
                v is not None
                # Sources that disagree ask for one rewrite that says so; later rounds only fix claims.
                and (v.unsupported or v.contradicted or (v.conflicts and rounds == 0))
                and rounds < self.s.verify_rounds
                and await self._ask_budget(run)
            ):
                rounds += 1
                fixed = await self._correct(run, answer, v)
                if fixed is None:
                    break
                answer = fixed
                cited = cited_ids(answer)
                if not cited:
                    break
                v = await self._verify(run, answer, cited)
        # Publish only the guarded, corrected answer. A provisional label cannot undo disclosure.
        self._emit(g, event("answerDelta", goal_id=g.id, text=answer))
        self._set_state(run, "done")
        await self._audit_async(run, "goal", None, f"done; evidence={len(g.evidence)} cited={len(cited)}")
        await self._auto_remember(run)
        self._emit_done(run)

    async def _auto_remember(self, run: Run) -> None:
        """Verified answers without contradictions are remembered for their employee."""
        g = run.goal
        if not self.memory or not self.s.memory_auto:
            return
        report = learning_report(g)
        if not report.eligible:
            await self._audit_async(
                run,
                "learning",
                None,
                f"not remembered: {','.join(report.reasons)} receipt={report.snapshot_sha256}",
            )
            return
        try:
            row = await self.memory.remember(g, "me", verified=True)
        except Exception as e:  # memory is a convenience: never fail the goal for it
            log.warning("could not remember goal %s: %s", g.id, type(e).__name__)
            return
        await self._audit_async(
            run,
            "memory",
            None,
            f"remembered for the employee ({row.chunks} excerpts) receipt={report.snapshot_sha256}",
        )

    async def remember(self, employee: Employee, goal_id: str, scope: str) -> dict[str, Any]:
        """Remember a finished goal for the employee (`me`) or share it as a department decision
        (`department`, with the same permission as writing to the knowledge base)."""
        from ..policy import can_write_kb

        if self.memory is None:
            raise GoalError("memory is disabled")
        goal = self.goal(employee, goal_id)
        if goal.state != "done" or not goal.answer:
            raise GoalError("only finished goals with an answer can be remembered")
        if scope == "department" and not can_write_kb(employee.role, self.kb_write_role(employee.department_id)):
            raise GoalError("only department admins can share decisions")
        row = await self.memory.remember(goal, scope)
        self.store.audit(
            goal.id,
            employee.id,
            "memory",
            None,
            f"remembered ({scope})",
            actor=employee.id,
            department_id=goal.department_id,
        )
        return {"id": row.id, "scope": row.scope, "chunks": row.chunks}

    async def forget(self, employee: Employee, memory_id: str) -> None:
        if self.memory is None:
            raise GoalError("memory is disabled")
        row = self.store.memory(memory_id)
        if row is None or (
            row.employee_id != employee.id
            and not (
                row.scope == "department" and row.department_id == employee.department_id and employee.role == "admin"
            )
        ):
            raise GoalError("memory not found")
        # memory.forget audits the revocation (actor = this employee).
        await self.memory.forget(row, actor=employee.id)

    def _save_answer(self, run: Run, answer: str, corrected: bool = False) -> None:
        g = run.goal
        title = f"respuesta {g.title}" + (" corregida" if corrected else "")
        art = self._write_artifact(g, "synthesis", title, answer)
        g.artifacts.append(art)
        self._emit(g, event("artifact", goal_id=g.id, artifact=art.dump()))
        self._audit(run, "artifact", "synthesis", f"answer {art.path}")

    async def _correct(self, run: Run, answer: str, v: Verification) -> str | None:
        """One correction round: rewrite the answer without the claims the verifier could not
        ground. The new answer passes the Safety Guard again; if anything fails, the previous
        (already checked) answer stays."""
        g = run.goal
        task = Task(
            id="correction",
            agent="mad",
            title="Fix unsupported claims" if g.locale == "en" else "Corregir afirmaciones sin respaldo",
            kind="synthesis",
            state="running",
            attempts=1,
            started_at=now_ms(),
        )
        g.tasks = [t for t in g.tasks if t.id != "correction"] + [task]
        self._emit_task(run, task)
        messages = [
            {"role": "system", "content": synthesis_system(g.locale)},
            {"role": "user", "content": correction_user(answer, v)},
        ]
        try:
            fixed = await self._model(run, "plan", messages, task=task, max_tokens=16_000, enable_thinking=True)
        except (LlmError, RouterUnavailable) as e:
            task.state, task.ended_at, task.error = "failed", now_ms(), str(e)
            self._emit_task(run, task)
            return None
        fixed = normalize_citations(fixed)
        verdict = await self.guard.check_output(g.text, fixed)
        self._guard_metric("answer", verdict)
        await self._audit_async(run, "guard", task.id, f"corrected answer: {verdict.reason}")
        if not fixed.strip() or not verdict.safe:
            task.state, task.ended_at = "failed", now_ms()
            task.error = "the corrected answer was empty or blocked; the previous answer stays"
            self._emit_task(run, task)
            return None
        task.state, task.ended_at, task.result = "done", now_ms(), fixed[:MAX_RESULT_CHARS]
        self._emit_task(run, task)
        g.answer = fixed
        g.verification, g.verification_answer_sha256 = None, None
        self._save_answer(run, fixed, corrected=True)
        detail = (
            f"answer corrected ({v.unsupported} unsupported, {v.contradicted} contradicted, "
            f"{len(v.conflicts)} source conflicts)"
        )
        await self._audit_async(run, "goal", task.id, detail)
        return fixed

    async def _verify(self, run: Run, answer: str, cited: list[str]) -> Verification | None:
        g = run.goal
        g.verification, g.verification_answer_sha256 = None, None
        self._set_state(run, "verifying")
        task = Task(
            id="verification",
            agent="verifier",
            title="Verify against the evidence" if g.locale == "en" else "Verificar contra la evidencia",
            kind="verification",
            state="running",
            attempts=1,
            started_at=now_ms(),
        )
        g.tasks = [t for t in g.tasks if t.id != "verification"] + [task]
        self._emit_task(run, task)
        ordered = [e for e in g.evidence if e.id in cited] + [e for e in g.evidence if e.id not in cited][:10]
        messages = [
            {"role": "system", "content": verifier_system(g.locale)},
            {"role": "user", "content": verifier_user(answer, ordered[:40])},
        ]
        try:
            text = await self._model(run, "plan", messages, task=task, max_tokens=6_000, enable_thinking=False)
        except (LlmError, RouterUnavailable) as e:
            task.state, task.ended_at, task.error = "failed", now_ms(), str(e)
            self._emit_task(run, task)
            return None
        v = parse_verification(text, g.evidence)
        if v is None:
            task.state, task.ended_at, task.error = "failed", now_ms(), "the verifier's answer was not valid JSON"
        else:
            g.verification = v
            g.verification_answer_sha256 = answer_digest(answer)
            task.state, task.ended_at, task.result = "done", now_ms(), v.summary
            counts = (
                f"supported={v.supported} unsupported={v.unsupported} contradicted={v.contradicted} "
                f"conflicts={len(v.conflicts)}"
            )
            self._log(
                run,
                task,
                "info",
                counts,
            )
            await self._audit_async(
                run,
                "verify",
                task.id,
                counts,
                actor="verifier",
            )
        self._emit_task(run, task)
        return v
