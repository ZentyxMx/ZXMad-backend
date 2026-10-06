"""NatsEventBus against a real NATS JetStream server (skipped unless MAD_TEST_NATS_URL is set).

docker run -d --name mad-nats-test -p 127.0.0.1:14222:4222 nats:2.15.0-alpine3.22 -js --auth testtoken
$env:MAD_TEST_NATS_URL = "nats://127.0.0.1:14222"; $env:MAD_TEST_NATS_TOKEN = "testtoken"
uv run pytest tests/test_nats_live.py -q
"""

import asyncio
import os
import uuid

import pytest

from mad_api.events import NatsEventBus

URL = os.environ.get("MAD_TEST_NATS_URL")
pytestmark = pytest.mark.skipif(not URL, reason="set MAD_TEST_NATS_URL to run against NATS")


async def drain(q: asyncio.Queue, n: int) -> list:
    return [await asyncio.wait_for(q.get(), 5) for _ in range(n)]


async def test_events_replay_from_a_sequence_and_domain_subjects():
    bus = NatsEventBus(URL, os.environ.get("MAD_TEST_NATS_TOKEN"), stream=f"MADTEST{uuid.uuid4().hex[:6].upper()}")
    # A dedicated stream name per run; subjects still live under mad.>, so use a unique employee.
    await bus.start()
    emp = f"e-{uuid.uuid4().hex[:8]}"
    try:
        live = await bus.open(emp)
        for i in range(5):
            bus.publish(emp, {"type": "log", "n": i})
        bus.publish(emp, {"type": "approval", "approval": {"id": "ap-1"}})
        got = await drain(live, 6)
        assert [e.get("n") for e in got[:5]] == [0, 1, 2, 3, 4]
        seqs = [e.seq for e in got]
        assert seqs == sorted(seqs)
        await bus.close(emp, live)
        # Reconnect after the third event: only the rest arrives.
        resumed = await bus.open(emp, after=seqs[2])
        rest = await drain(resumed, 3)
        assert [e.seq for e in rest] == seqs[3:]
        await bus.close(emp, resumed)
        # The approval also went to the plan's domain subject.
        sub = await bus.js.subscribe("mad.approval.required", stream=bus.stream, ordered_consumer=True)
        msg = await sub.next_msg(timeout=5)
        assert b'"employeeId"' in msg.data
        await sub.unsubscribe()
    finally:
        await bus.js.delete_stream(bus.stream)
        await bus.stop()
