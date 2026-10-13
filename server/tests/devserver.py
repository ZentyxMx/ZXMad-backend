"""MAD API on a scripted model pool, for trying MADI against the server without GPUs.

    uv run python -m tests.devserver [--port 8765]

Everything is throwaway: SQLite and artifacts in a temp folder, Qdrant in memory, the vLLM
pool and agents replaced by the test fakes. It listens on 127.0.0.1 only and prints a demo
employee token for MADI > Settings > MAD server (URL http://127.0.0.1:<port>).
"""

from __future__ import annotations

import argparse
import asyncio
import tempfile
from pathlib import Path

import httpx
import uvicorn
from qdrant_client import AsyncQdrantClient

from mad_api.config import Endpoint, Settings
from mad_api.main import build_services, create_app

from .conftest import POOL, FakeRunner, Pool

DEMO_DOC = """# Aprobaciones en MADI

MADI aprueba permisos con una tarjeta: Denegar (N), Permitir (Y) o Siempre.
Si nadie responde a tiempo, el hook no decide y Claude Code pregunta en la terminal.
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    data = Path(tempfile.mkdtemp(prefix="mad-devserver-"))
    settings = Settings(
        database_url=f"sqlite:///{data / 'mad.db'}",
        plan=Endpoint(url=POOL, model="mad-plan", thinking_switch=True),
        work=Endpoint(url=POOL, model="mad-work"),
        code=Endpoint(url=POOL, model="mad-code"),
        guard=Endpoint(url=POOL, model="mad-guard", max_tokens=100),
        cors_origins=[],
    )
    services = build_services(
        settings,
        data / "artifacts",
        http=httpx.AsyncClient(transport=httpx.MockTransport(Pool().handler)),
        qdrant=AsyncQdrantClient(location=":memory:"),
        runner=FakeRunner(),
    )
    store = services.store
    store.create_all()
    dept = store.create_department("Demo")
    _, token = store.create_employee(dept.id, "Demo", "demo@example.com")
    doc_id = store.upsert_document(dept.id, "aprobaciones.md", 0, "devserver")
    chunks = asyncio.run(services.kb.ingest(dept.id, doc_id, "aprobaciones.md", DEMO_DOC))
    store.upsert_document(dept.id, "aprobaciones.md", chunks, "devserver")

    print(f"MAD dev server: http://127.0.0.1:{args.port}  data: {data}")
    print(f"demo token: {token}", flush=True)
    uvicorn.run(create_app(services), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
