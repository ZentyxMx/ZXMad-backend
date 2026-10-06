"""Append-only audit chain. Every entry of a scope (a goal, or `kb-<department>` for knowledge
base changes) carries `seq`, `prevHash` and `hash = SHA-256(prevHash + canonical entry)`, so a
changed or removed entry breaks the chain from that point on. The database also refuses
UPDATE and DELETE on the table (trigger created by the migrations).

The canonical form and the hash function must never change: old chains are verified with it.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

GENESIS = "0" * 64
MAX_DETAIL = 2_000


def canonical(entry: dict[str, Any]) -> str:
    keys = ("scope", "seq", "at", "kind", "actor", "model", "taskId", "employeeId", "departmentId", "detail")
    return json.dumps({k: entry.get(k) for k in keys}, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def entry_hash(prev_hash: str, entry: dict[str, Any]) -> str:
    return hashlib.sha256((prev_hash + canonical(entry)).encode()).hexdigest()


def clip(detail: str) -> str:
    return detail if len(detail) <= MAX_DETAIL else detail[: MAX_DETAIL - 1] + "…"


def verify(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Recomputes a scope's chain (entries in `seq` order, as `Store.audit_of` returns them)."""
    prev = GENESIS
    for i, e in enumerate(entries, start=1):
        if e.get("seq") != i or e.get("prevHash") != prev or entry_hash(prev, e) != e.get("hash"):
            return {"ok": False, "entries": len(entries), "brokenAt": i}
        prev = e["hash"]
    return {"ok": True, "entries": len(entries), "brokenAt": None, "head": prev}
