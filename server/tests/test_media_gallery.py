"""The media gallery over HTTP: pages with their total and small thumbnails, only for the owner."""

import io
import time

import httpx
from fastapi.testclient import TestClient
from PIL import Image
from qdrant_client import AsyncQdrantClient

from mad_api.api.goals import thumbnail
from mad_api.config import Endpoint, Settings
from mad_api.main import build_services, create_app
from mad_api.models import Artifact, now_ms

from .conftest import POOL, FakeRunner, Pool


def png(width: int, height: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), "red").save(buf, "PNG")
    return buf.getvalue()


def test_gallery_pages_and_thumbnails(tmp_path):
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'a.db'}", guard=Endpoint(url=POOL, model="mad-guard"))
    svc = build_services(
        settings,
        tmp_path / "artifacts",
        http=httpx.AsyncClient(transport=httpx.MockTransport(Pool().handler)),
        qdrant=AsyncQdrantClient(location=":memory:"),
        runner=FakeRunner(),
    )
    with TestClient(create_app(svc)) as c:
        dept = svc.store.create_department("Ventas")
        _, ana = svc.store.create_employee(dept.id, "Ana")
        _, luis = svc.store.create_employee(dept.id, "Luis")
        h, other = {"Authorization": f"Bearer {ana}"}, {"Authorization": f"Bearer {luis}"}
        gid = c.post("/v1/goals", headers=h, json={"text": "Imágenes", "autonomy": "advisor"}).json()["id"]
        deadline = time.monotonic() + 10
        while c.get(f"/v1/goals/{gid}", headers=h).json()["state"] != "proposed":
            assert time.monotonic() < deadline
            time.sleep(0.05)
        goal = svc.store.load_goal(gid)
        files = {"big.png": png(1200, 600), "video.mp4": b"\x00\x00\x00\x18ftypmp42", "broken.png": b"\x89PNGxx"}
        for n, (name, data) in enumerate(files.items()):
            path = svc.brain.workspace.write_bytes((gid,), name, data, settings.max_media_bytes)
            kind, mime = ("video", "video/mp4") if name.endswith("mp4") else ("image", "image/png")
            goal.artifacts.append(
                Artifact(
                    id=f"a-{n}",
                    task_id="t1",
                    name=name,
                    kind=kind,
                    size=len(data),
                    path=path,
                    created_at=now_ms() + n,
                    mime_type=mime,
                )
            )
        svc.store.save_goal(goal)

        everything = c.get("/v1/media", headers=h)
        assert everything.headers["x-total-count"] == "3" and len(everything.json()) == 3
        page = c.get("/v1/media?offset=1&limit=1", headers=h)
        assert [m["id"] for m in page.json()] == ["a-1"] and page.headers["x-total-count"] == "3"
        assert c.get("/v1/media?limit=0", headers=h).status_code == 422
        assert c.get("/v1/media", headers=other).json() == []

        thumb = c.get(f"/v1/goals/{gid}/artifacts/a-0/thumbnail?size=128", headers=h)
        assert thumb.status_code == 200 and thumb.headers["content-type"] == "image/jpeg"
        with Image.open(io.BytesIO(thumb.content)) as im:
            assert im.size == (128, 64)
        assert c.get(f"/v1/goals/{gid}/artifacts/a-0/thumbnail", headers=other).status_code == 404
        assert c.get(f"/v1/goals/{gid}/artifacts/a-1/thumbnail", headers=h).status_code == 409
        assert c.get(f"/v1/goals/{gid}/artifacts/a-2/thumbnail", headers=h).status_code == 422
        assert c.get(f"/v1/goals/{gid}/artifacts/a-0/thumbnail?size=4000", headers=h).status_code == 422
        svc.store.engine.dispose()


def test_huge_images_are_refused_before_decoding(monkeypatch):
    import mad_api.api.goals as goals_api

    monkeypatch.setattr(goals_api, "MAX_THUMBNAIL_SOURCE_PIXELS", 100)
    try:
        thumbnail(png(20, 20), 64)
    except ValueError as e:
        assert "too large" in str(e)
    else:
        raise AssertionError("a huge image was not refused")
