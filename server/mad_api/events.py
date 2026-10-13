"""Event fabric. Clients get their events over SSE; every event has an increasing id so a client
can reconnect with `Last-Event-ID` and receive what it missed.

- `EventBus`: in-process, keeps the last `MAD_EVENT_REPLAY` events per employee (PC mode, tests).
- `NatsEventBus`: NATS JetStream, stream `MAD` on `mad.>`. Client events go to
  `mad.ui.<employee>` (the stream sequence is the event id); domain events go to the subjects of
  the plan (`mad.objective.created`, `mad.task.completed`, `mad.audit.recorded`…) for other
  consumers. Publishing keeps order through a single publisher task.

When a client resumes but the bus cannot promise it every event it missed (MAD restarted, or
the replay buffer dropped some), the stream starts with `{"type": "resync"}` (no id): the client
reloads its state instead of trusting the replay. Ids only grow, also across restarts.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections import deque
from typing import Any

log = logging.getLogger("mad")

# First event of a resumed stream that may have a gap: the client reloads its state.
RESYNC: dict[str, Any] = {"type": "resync"}


class Ev(dict):
    """An event (the JSON sent to clients) plus its id, which travels as the SSE `id:`."""

    seq: int = 0

    @classmethod
    def of(cls, seq: int, data: dict[str, Any]) -> Ev:
        ev = cls(data)
        ev.seq = seq
        return ev


def domain_subject(ev: dict[str, Any]) -> str | None:
    """The plan's NATS subject for a client event, when it has one."""
    kind = ev.get("type")
    if kind == "goal" and (ev.get("goal") or {}).get("state") == "planning":
        return "mad.objective.created"
    if kind == "plan":
        return "mad.plan.created"
    if kind == "task":
        state = (ev.get("task") or {}).get("state")
        if state == "running":
            return "mad.task.started"
        if state in ("done", "failed", "cancelled"):
            return "mad.task.completed"
        return None
    return {
        "approval": "mad.approval.required",
        "approvalClosed": "mad.approval.resolved",
        "artifact": "mad.artifact.created",
        "done": "mad.objective.completed",
    }.get(kind or "")


class EventBus:
    """Per-employee fan-out with a replay buffer."""

    def __init__(self, replay: int = 1_000) -> None:
        self._subs: dict[str, set[asyncio.Queue[Ev]]] = {}
        self._recent: dict[str, deque[Ev]] = {}
        self._replay = replay
        # Ids start at this process's start time (µs), so they keep growing across restarts and an
        # id from before the restart is recognised (its events are gone with the old process).
        self._base = time.time_ns() // 1_000
        self._seq = self._base
        # Per employee: the newest id the replay buffer had to drop.
        self._evicted: dict[str, int] = {}
        self.loop: asyncio.AbstractEventLoop | None = None

    async def start(self) -> None:
        self.loop = asyncio.get_running_loop()

    async def stop(self) -> None:
        return None

    def subscribe(self, employee_id: str, after: int | None = None) -> asyncio.Queue[Ev]:
        q: asyncio.Queue[Ev] = asyncio.Queue(maxsize=2_000)
        if after is not None:
            if after < self._base or after > self._seq or after < self._evicted.get(employee_id, 0):
                self._put(q, Ev.of(0, RESYNC))
            for ev in self._recent.get(employee_id, ()):
                if ev.seq > after:
                    self._put(q, ev)
        self._subs.setdefault(employee_id, set()).add(q)
        return q

    def unsubscribe(self, employee_id: str, q: asyncio.Queue[Ev]) -> None:
        self._subs.get(employee_id, set()).discard(q)

    async def open(self, employee_id: str, after: int | None = None) -> asyncio.Queue[Ev]:
        return self.subscribe(employee_id, after)

    async def close(self, employee_id: str, q: asyncio.Queue[Ev]) -> None:
        self.unsubscribe(employee_id, q)

    @staticmethod
    def _put(q: asyncio.Queue[Ev], ev: Ev) -> None:
        if q.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                q.get_nowait()
        q.put_nowait(ev)

    def publish(self, employee_id: str, ev: dict[str, Any]) -> None:
        self._seq += 1
        item = Ev.of(self._seq, ev)
        if self._replay:
            recent = self._recent.setdefault(employee_id, deque(maxlen=self._replay))
            if len(recent) == recent.maxlen:
                self._evicted[employee_id] = recent[0].seq
            recent.append(item)
        for q in list(self._subs.get(employee_id, ())):
            self._put(q, item)

    def domain(self, subject: str, payload: dict[str, Any]) -> None:
        """Domain events only exist on NATS; the in-process bus has no other consumers."""
        return None


class NatsEventBus(EventBus):
    def __init__(self, url: str, token: str | None, stream: str = "MAD", replay: int = 1_000) -> None:
        super().__init__(replay=0)
        self.url = url
        self.token = token
        self.stream = stream
        self.max_msgs_per_subject = max(replay, 1)
        self._out: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue(maxsize=50_000)
        self._publisher: asyncio.Task[None] | None = None
        self._subs_nats: dict[int, Any] = {}
        self.nc: Any = None
        self.js: Any = None

    async def start(self) -> None:
        import nats
        from nats.js.api import StreamConfig

        await super().start()
        self.nc = await nats.connect(self.url, token=self.token, name="mad-api", max_reconnect_attempts=-1)
        self.js = self.nc.jetstream()
        config = StreamConfig(
            name=self.stream,
            subjects=["mad.>"],
            max_msgs_per_subject=self.max_msgs_per_subject,
            max_age=7 * 86_400,
        )
        try:
            await self.js.add_stream(config)
        except Exception:
            await self.js.update_stream(config)
        self._publisher = asyncio.ensure_future(self._publish_loop())

    async def stop(self) -> None:
        if self._publisher is not None:
            # Let queued events reach NATS before closing.
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._out.join(), timeout=5)
            self._publisher.cancel()
        if self.nc is not None:
            with contextlib.suppress(Exception):
                await self.nc.drain()

    async def _publish_loop(self) -> None:
        while True:
            subject, payload = await self._out.get()
            try:
                await self.js.publish(subject, payload)
            except Exception as e:  # NATS down: the event is lost for replay, not for the goal
                log.warning("event not published to %s: %s", subject, type(e).__name__)
            finally:
                self._out.task_done()

    def _enqueue(self, subject: str, data: dict[str, Any]) -> None:
        payload = json.dumps(data, ensure_ascii=False).encode()
        try:
            self._out.put_nowait((subject, payload))
        except asyncio.QueueFull:
            log.warning("event queue full; dropping an event for %s", subject)

    def publish(self, employee_id: str, ev: dict[str, Any]) -> None:
        self._enqueue(f"mad.ui.{employee_id}", ev)
        subject = domain_subject(ev)
        if subject:
            self._enqueue(subject, {"employeeId": employee_id, **ev})

    def domain(self, subject: str, payload: dict[str, Any]) -> None:
        self._enqueue(subject, payload)

    def subscribe(self, employee_id: str, after: int | None = None) -> asyncio.Queue[Ev]:
        raise RuntimeError("NatsEventBus subscriptions are async: use open()")

    async def open(self, employee_id: str, after: int | None = None) -> asyncio.Queue[Ev]:
        from nats.js.api import ConsumerConfig, DeliverPolicy

        q: asyncio.Queue[Ev] = asyncio.Queue(maxsize=2_000)
        subject = f"mad.ui.{employee_id}"
        if after is not None and await self._gap(subject, after):
            self._put(q, Ev.of(0, RESYNC))

        async def on_msg(msg: Any) -> None:
            try:
                data = json.loads(msg.data)
            except ValueError:
                return
            self._put(q, Ev.of(int(msg.metadata.sequence.stream), data))

        if after is None:
            config = ConsumerConfig(deliver_policy=DeliverPolicy.NEW)
        else:
            config = ConsumerConfig(deliver_policy=DeliverPolicy.BY_START_SEQUENCE, opt_start_seq=after + 1)
        sub = await self.js.subscribe(subject, stream=self.stream, cb=on_msg, ordered_consumer=True, config=config)
        self._subs_nats[id(q)] = sub
        return q

    async def _gap(self, subject: str, after: int) -> bool:
        """Whether JetStream may have dropped some of this subject's events after `after`: older
        than the stream, newer than anything in it, or the subject is at its per-subject limit
        (the oldest go first). Unsure counts as a gap: a needless reload is harmless."""
        try:
            state = (await self.js.stream_info(self.stream, subjects_filter=subject)).state
        except Exception:
            return True
        held = (state.subjects or {}).get(subject, 0)
        return after + 1 < state.first_seq or after > state.last_seq or held >= self.max_msgs_per_subject

    async def close(self, employee_id: str, q: asyncio.Queue[Ev]) -> None:
        sub = self._subs_nats.pop(id(q), None)
        if sub is not None:
            with contextlib.suppress(Exception):
                await sub.unsubscribe()


def build_bus(nats_url: str | None, nats_token: str | None, stream: str, replay: int) -> EventBus:
    if nats_url:
        return NatsEventBus(nats_url, nats_token, stream, replay)
    return EventBus(replay)
