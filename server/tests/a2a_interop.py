"""Interop check of MAD's A2A server against the official SDK's v1.0 types (strict parsing:
any unknown or wrongly shaped field fails). Not part of the suite: a2a-sdk pulls protobuf and
google-api-core, so it runs in its own environment against a running MAD.

    uv run python -m tests.devserver                        # one terminal (prints a token)
    uv run --no-project --with a2a-sdk==1.2.2 --with httpx python tests/a2a_interop.py <token>
"""

import json
import sys

import httpx
from a2a import types as t
from google.protobuf.json_format import ParseDict

URL = sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:8765"
TOKEN = sys.argv[1]
H = {"Authorization": f"Bearer {TOKEN}", "A2A-Version": "1.0"}

card = httpx.get(f"{URL}/.well-known/agent-card.json").json()
ParseDict(card, t.AgentCard())
print("agent card: valid v1.0 AgentCard,", [s["id"] for s in card["skills"]])

msg = {"messageId": "m-1", "role": "ROLE_USER", "parts": [{"text": "¿Cómo aprueba permisos MADI?"}], "contextId": "c-1"}
ParseDict({"message": msg}, t.SendMessageRequest())
r = httpx.post(
    f"{URL}/a2a",
    headers=H,
    timeout=120,
    json={"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {"message": msg}},
).json()
resp = ParseDict(r["result"], t.SendMessageResponse())
print(
    "SendMessage: valid SendMessageResponse, state",
    t.TaskState.Name(resp.task.status.state),
    "artifacts",
    [a.name for a in resp.task.artifacts],
)

g = httpx.post(
    f"{URL}/a2a",
    headers=H,
    json={"jsonrpc": "2.0", "id": 2, "method": "GetTask", "params": {"id": resp.task.id, "historyLength": 1}},
).json()
ParseDict(g["result"], t.Task())
lst = httpx.post(
    f"{URL}/a2a", headers=H, json={"jsonrpc": "2.0", "id": 3, "method": "ListTasks", "params": {"contextId": "c-1"}}
).json()
ParseDict(lst["result"], t.ListTasksResponse())
print("GetTask / ListTasks: valid")

events = 0
with httpx.stream(
    "POST",
    f"{URL}/a2a",
    headers=H,
    timeout=120,
    json={
        "jsonrpc": "2.0",
        "id": 4,
        "method": "SendStreamingMessage",
        "params": {"message": {**msg, "messageId": "m-2"}},
    },
) as s:
    for line in s.iter_lines():
        if line.startswith("data: "):
            ParseDict(json.loads(line[6:])["result"], t.StreamResponse())
            events += 1
print(f"SendStreamingMessage: {events} valid StreamResponse events")
