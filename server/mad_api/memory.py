"""MAD's memory (phase 11.7, docs/plan-maestro.md §18): verified past answers and shared
decisions, searchable by the agents. Memory never becomes authority: every excerpt carries its
provenance (goal, date, scope) and the trust level `memory`, below the department's documents,
and prompts say it may be outdated.

One Qdrant collection (`mad_memory`) partitioned like the knowledge base: tenant `emp:<id>` for
an employee's own memories, `dept:<id>` for decisions shared with a department.
"""

from __future__ import annotations

import time
from typing import Any

from .models import Goal
from .rag import Hit, KnowledgeBase
from .store import MemoryRow, Store

MAX_MEMORY_CHARS = 12_000


def tenant(scope: str, employee_id: str, department_id: str) -> str:
    return f"dept:{department_id}" if scope == "department" else f"emp:{employee_id}"


def memory_text(goal: Goal) -> str:
    when = time.strftime("%Y-%m-%d", time.gmtime(goal.updated_at / 1000))
    answer = (goal.answer or "")[:MAX_MEMORY_CHARS]
    return f"# {goal.title}\n\nFecha: {when}\n\n## Pregunta\n\n{goal.text[:2_000]}\n\n## Respuesta\n\n{answer}\n"


class Memory:
    def __init__(self, client: Any, store: Store, collection: str = "mad_memory", embed: Any = None):
        self.kb = KnowledgeBase(client, collection, embed=embed)
        self.store = store

    async def remember(self, goal: Goal, scope: str) -> MemoryRow:
        """Indexes a finished goal's answer (scope `me` or `department`). Remembering again
        replaces the earlier copy of the same goal and scope."""
        for old in self.store.memories_of_goal(goal.id):
            if old.scope == scope:
                await self.forget(old)
        source = f"memoria: {goal.title[:80]}"
        t = tenant(scope, goal.owner_id, goal.department_id)
        doc_id = f"mem-{goal.id}-{scope}"
        chunks = await self.kb.ingest(t, doc_id, source + ".md", memory_text(goal), goal.owner_id, "memory")
        return self.store.add_memory(goal.id, goal.owner_id, goal.department_id, scope, goal.title, chunks)

    async def forget(self, row: MemoryRow) -> None:
        await self.kb.delete_document(
            tenant(row.scope, row.employee_id, row.department_id), f"mem-{row.goal_id}-{row.scope}"
        )
        self.store.delete_memory(row.id)

    async def forget_goal(self, goal_id: str) -> None:
        for row in self.store.memories_of_goal(goal_id):
            await self.forget(row)

    async def search(self, employee_id: str, department_id: str, query: str, k: int = 6) -> list[Hit]:
        own = await self.kb.search(f"emp:{employee_id}", query, k, collection_name="memoria")
        shared = await self.kb.search(f"dept:{department_id}", query, k, collection_name="decisiones")
        hits = sorted([*own, *shared], key=lambda h: -h.score)[:k]
        for h in hits:
            h.trust = "memory"
        return hits

    def has_any(self, employee_id: str, department_id: str) -> bool:
        return bool(self.store.memories_of(employee_id, department_id))
