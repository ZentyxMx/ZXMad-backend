"""Records what a running MAD server sends for one goal, as the API contract fixture
(`tests/mad-contract.json`). MADI keeps a copy in `src/panels/mad/model/mad-contract.json`
and its tests fail if the shapes drift: copy it there after a change.

    uv run python -m tests.devserver            # in one terminal
    uv run python -m tests.capture_fixture <token> [--url http://127.0.0.1:8765]
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

import httpx

from mad_api.contracts import API_VERSION, supports_contract

from .capture_repo_import import capture as capture_repo_import

OUT = Path(__file__).resolve().parent / "mad-contract.json"


async def capture(client: httpx.AsyncClient) -> dict:
    async def get(path: str) -> dict | list:
        response = await client.get(path)
        response.raise_for_status()
        return response.json()

    info = await get("/v1/info")
    if not isinstance(info, dict) or type(info.get("api")) is not int or info["api"] != API_VERSION:
        raise ValueError("capture requires MAD API v1")
    response = await client.post("/v1/goals", json={"text": "¿Cómo aprueba permisos MADI?", "autonomy": "advisor"})
    response.raise_for_status()
    gid = response.json()["id"]
    events: list[dict] = []
    event_ids: list[str | None] = []
    ready = asyncio.Event()

    async def listen() -> None:
        async with client.stream("GET", "/v1/events", params={"goal": gid}, timeout=30) as r:
            r.raise_for_status()
            if r.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "text/event-stream":
                raise ValueError("capture requires an SSE response")
            ready.set()
            data: list[str] = []
            event_id = None
            size = 0
            async for line in r.aiter_lines():
                size += len(line.encode("utf-8"))
                if size > 32 * 1024 * 1024 or len(events) >= 10_000:
                    raise ValueError("capture exceeded its event limit")
                if line.startswith("data:"):
                    data.append(line[5:].removeprefix(" "))
                elif line.startswith("id:"):
                    event_id = line[3:].strip()
                elif not line and data:
                    event = json.loads("\n".join(data))
                    data = []
                    if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                        raise ValueError("invalid SSE event")
                    if event["type"] == "resync":
                        raise ValueError("capture has an event gap; repeat on a disposable server")
                    events.append(event)
                    event_ids.append(event_id)
                    event_id = None
                    if event["type"] == "done" and event.get("goalId") == gid:
                        return
            raise ValueError("event stream ended without the goal's done event")

    # A listener error cancels the capture; timeouts cannot silently publish a partial fixture.
    async with asyncio.timeout(90), asyncio.TaskGroup() as group:
        group.create_task(listen())
        await ready.wait()
        # Advisor goals stop at a proposed plan; executing before planning ends is a 409.
        while (await get(f"/v1/goals/{gid}")).get("state") != "proposed":  # type: ignore[union-attr]
            await asyncio.sleep(0.1)
        response = await client.post(f"/v1/goals/{gid}/execute")
        response.raise_for_status()

    goal = await get(f"/v1/goals/{gid}")
    if not isinstance(goal, dict) or goal.get("state") != "done":
        raise ValueError("the captured goal did not complete successfully")
    response = await client.post("/v1/kb/search", json={"query": "aprobaciones", "k": 3})
    response.raise_for_status()

    fixture = {
        "info": info,
        "repoImport": await asyncio.to_thread(capture_repo_import),
        "goal": goal,
        "goals": await get("/v1/goals"),
        "agents": await get("/v1/agents"),
        "audit": await get(f"/v1/goals/{gid}/audit"),
        "kb": await get("/v1/kb"),
        "hits": response.json(),
        "events": events,
        "eventIds": event_ids,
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
        "auditVerify": await get(f"/v1/goals/{gid}/audit/verify"),
        "documents": await get("/v1/kb/documents"),
    }
    optional = (
        ("capabilities", "capabilities", "/v1/capabilities"),
        ("agentTeams", "agentTemplates", "/v1/agent-templates"),
        ("agentTeams", "agentInstances", f"/v1/goals/{gid}/agent-instances"),
        ("manualTeams", "teamOptions", "/v1/team-options"),
        ("readiness", "readiness", "/v1/readiness"),
        ("agentSkills", "skills", "/v1/skills"),
        ("eccSkills", "eccSkills", "/v1/skills?includeEcc=true"),
    )
    for contract, key, path in optional:
        if supports_contract(info, contract):
            fixture[key] = await get(path)
    if supports_contract(info, "executionEvidence"):
        pages = []
        offset = 0
        total = None
        task_ids = set()
        while True:
            page = await get(f"/v1/goals/{gid}/execution-evidence?offset={offset}&limit=100")
            if not isinstance(page, dict) or page.get("schemaVersion") != 1 or page.get("goalId") != gid:
                raise ValueError("invalid execution evidence page")
            if page.get("offset") != offset or page.get("approvalsTruncated") is not False:
                raise ValueError("incomplete execution evidence")
            if type(page.get("total")) is not int or page["total"] < 0 or not isinstance(page.get("items"), list):
                raise ValueError("invalid execution evidence count")
            if total is not None and page["total"] != total:
                raise ValueError("execution evidence changed during capture")
            total = page["total"]
            for item in page["items"]:
                task_id = item.get("taskId") if isinstance(item, dict) else None
                if not isinstance(task_id, str) or task_id in task_ids or item.get("goalId") != gid:
                    raise ValueError("invalid or duplicate task in execution evidence")
                task_ids.add(task_id)
            pages.append(page)
            following = page.get("nextOffset")
            if following is None:
                if len(task_ids) != total:
                    raise ValueError("execution evidence ended before all tasks were captured")
                break
            if (
                type(following) is not int
                or following <= offset
                or following != offset + len(page["items"])
                or len(pages) >= 100
            ):
                raise ValueError("invalid evidence pagination")
            offset = following
        fixture["executionEvidence"] = pages[0]
        fixture["executionEvidencePages"] = pages
    return fixture


async def run(url: str, token: str) -> None:
    async with httpx.AsyncClient(base_url=url, headers={"Authorization": f"Bearer {token}"}, timeout=30) as client:
        fixture = await capture(client)
    # Replace only after every HTTP request and the complete SSE capture have succeeded.
    temporary = OUT.with_suffix(".json.tmp")
    try:
        temporary.write_text(json.dumps(fixture, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        temporary.replace(OUT)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"{len(fixture['events'])} events -> {OUT}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("token")
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    args = parser.parse_args()
    asyncio.run(run(args.url, args.token))


if __name__ == "__main__":
    main()
