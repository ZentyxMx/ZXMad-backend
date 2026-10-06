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
        "goal": client.get(f"/v1/goals/{gid}").json(),
        "goals": client.get("/v1/goals").json(),
        "agents": client.get("/v1/agents").json(),
        "audit": client.get(f"/v1/goals/{gid}/audit").json(),
        "kb": client.get("/v1/kb").json(),
        "hits": client.post("/v1/kb/search", json={"query": "aprobaciones", "k": 3}).json(),
        "events": events,
        "tokensApproval": {
            "id": "ap-0",
            "goalId": gid,
            "taskId": None,
            "createdAt": 1,
            "kind": "tokens",
            "spentTokens": 210,
            "budgetTokens": 200,
            "proposedTokens": 50210,
            "daily": False,
        },
    }
    OUT.write_text(json.dumps(fixture, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{len(events)} events -> {OUT}")


if __name__ == "__main__":
    main()
