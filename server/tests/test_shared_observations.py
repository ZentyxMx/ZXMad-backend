"""P6-01: what one process observed of media generation is reported by every process, without
any readiness check calling the provider."""

import time

import httpx
from fastapi.testclient import TestClient
from qdrant_client import AsyncQdrantClient

from mad_api.config import Endpoint, Settings
from mad_api.main import build_services, create_app
from mad_api.media import Generated, MediaError, NvidiaMedia
from mad_api.models import now_ms
from mad_api.store import Store

from .conftest import POOL, FakeRunner, Pool


def media(store: Store | None) -> NvidiaMedia:
    def refuse(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must never be called
        raise AssertionError(f"readiness called the provider: {request.url}")

    http = httpx.AsyncClient(transport=httpx.MockTransport(refuse))
    return NvidiaMedia(http, "nvapi-test", "https://genai.test", "https://status.test", "img", "vid", store=store)


async def generated() -> Generated:
    return Generated(b"png", "image/png", 7)


async def failed() -> Generated:
    raise MediaError("unavailable", "provider down")


async def test_an_observation_in_one_process_is_reported_by_another(tmp_path):
    store = Store(f"sqlite:///{tmp_path / 'mad.db'}")
    store.create_all()
    worker, api = media(store), media(store)
    await worker._observe("image", generated())
    assert worker.health("image").status == "ready"
    assert api.health("image") is None  # not loaded yet: nothing invented
    api.load_shared()
    assert api.health("image").status == "ready" and api.health("video") is None
    # A newer failure elsewhere wins over this process's older success.
    try:
        await api._observe("image", failed())
    except MediaError:
        pass
    worker.load_shared()
    assert worker.health("image").status == "unavailable"
    # A late, older observation never replaces a newer one in the database.
    store.save_observation("media.image", "ready", 1, 2)
    assert store.observations("media.")[0].status == "unavailable"
    # Expired observations are reported as unknown, not as their last status.
    store.save_observation("media.video", "ready", now_ms(), now_ms() - 1)
    api.load_shared()
    assert api.health("video").status == "unknown"


def test_readiness_reports_the_shared_observation(tmp_path):
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'api.db'}", guard=Endpoint(url=POOL, model="mad-guard"))
    svc = build_services(
        settings,
        tmp_path / "artifacts",
        http=httpx.AsyncClient(transport=httpx.MockTransport(Pool().handler)),
        qdrant=AsyncQdrantClient(location=":memory:"),
        runner=FakeRunner(),
    )
    with TestClient(create_app(svc)) as c:
        svc.brain.media = media(svc.store)
        dept = svc.store.create_department("Ventas")
        _, ana = svc.store.create_employee(dept.id, "Ana")
        # Another process generated an image a moment ago.
        svc.store.save_observation("media.image", "ready", now_ms(), now_ms() + 300_000)
        report = c.get("/v1/readiness", headers={"Authorization": f"Bearer {ana}"}).json()
        image = next(check for check in report["checks"] if check["id"] == "media.image")
        assert image["status"] == "ready" and image["method"] == "observation"
        assert image["reason"] == "executionObserved" and image["validUntil"] > time.time() * 1000
        video = next(check for check in report["checks"] if check["id"] == "media.video")
        assert video["status"] == "unknown" and video["reason"] == "notObserved"
        svc.store.engine.dispose()
