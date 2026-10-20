"""Records what a running MAD server sends for one goal, as the API contract fixture
(`tests/mad-contract.json`). MADI keeps a copy in `src/panels/mad/model/mad-contract.json`
and its tests fail if the shapes drift: copy it there after a change.

    uv run python -m tests.devserver            # in one terminal
    uv run python -m tests.capture_fixture <token> [--url http://127.0.0.1:8765]
"""

from __future__ import annotations

import argparse
import json
import threading
from pathlib import Path

import httpx

from .capture_repo_import import capture as capture_repo_import

OUT = Path(__file__).resolve().parent / "mad-contract.json"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("token")
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    args = parser.parse_args()
    headers = {"Authorization": f"Bearer {args.token}"}
    client = httpx.Client(base_url=args.url, headers=headers, timeout=30)

    gid = client.post("/v1/goals", json={"text": "¿Cómo aprueba permisos MADI?", "autonomy": "advisor"}).json()["id"]
    events: list[dict] = []
    ready = threading.Event()

    def listen() -> None:
        with httpx.stream("GET", f"{args.url}/v1/events", params={"goal": gid}, headers=headers, timeout=60) as r:
            ready.set()
            for line in r.iter_lines():
                if line.startswith("data: "):
                    events.append(json.loads(line[6:]))

    t = threading.Thread(target=listen, daemon=True)
    t.start()
    ready.wait(10)
    client.post(f"/v1/goals/{gid}/execute").raise_for_status()
    t.join(60)

    fixture = {
        "repoImport": capture_repo_import(),
        "goal": client.get(f"/v1/goals/{gid}").json(),
        "goals": client.get("/v1/goals").json(),
        "executionEvidence": client.get(f"/v1/goals/{gid}/execution-evidence").json(),
        "teamOptions": client.get("/v1/team-options").json(),
        "agents": client.get("/v1/agents").json(),
        "capabilities": client.get("/v1/capabilities").json(),
        "agentTemplates": client.get("/v1/agent-templates").json(),
        "agentInstances": client.get(f"/v1/goals/{gid}/agent-instances").json(),
        "audit": client.get(f"/v1/goals/{gid}/audit").json(),
        "kb": client.get("/v1/kb").json(),
        "hits": client.post("/v1/kb/search", json={"query": "aprobaciones", "k": 3}).json(),
        "events": events,
        # Approval cards as MAD sends them (fields the scripted run does not produce).
        "tokensApproval": {
            "id": "ap-0",
            "goalId": gid,
            "taskId": None,
            "createdAt": 1,
            "expiresAt": 3_600_001,
            "kind": "tokens",
            "scope": "goal",
            "unit": "tokens",
            "spentTokens": 210,
            "budgetTokens": 200,
            "proposedTokens": 50210,
            "spentUsd": 0.0,
            "budgetUsd": 0.0,
            "proposedUsd": None,
            "daily": False,
            "risk": "medium",
            "actionHash": "0" * 64,
            "action": "raise the goal tokens budget from 200 to 50210",
            "actor": "mad",
            "actionClass": "WRITE",
        },
        "taskApproval": {
            "id": "ap-1",
            "goalId": gid,
            "taskId": "p1",
            "createdAt": 1,
            "expiresAt": 3_600_001,
            "kind": "task",
            "taskTitle": "Publicar el resumen",
            "agent": "publisher",
            "impact": "cited findings",
            "risk": "high",
            "actionHash": "1" * 64,
            "action": "publisher: Publicar el resumen",
            "actor": "publisher",
            "actionClass": "EXTERNAL_SIDE_EFFECT",
        },
        "auditVerify": client.get(f"/v1/goals/{gid}/audit/verify").json(),
        "documents": client.get("/v1/kb/documents").json(),
    }
    OUT.write_text(json.dumps(fixture, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{len(events)} events -> {OUT}")


if __name__ == "__main__":
    main()
