"""P5-08: scanned PDF pages and document photos become text through the operator's OCR program,
only when enabled, bounded, and marked as recognized text."""

import base64
import io
import sys

import pytest
from PIL import Image

from mad_api.documents import DocumentError, OcrConfig, decode, pdf_text, run_ocr

# Stands in for `tesseract stdin stdout -l <langs>`: reads the image on stdin, prints its "text".
FAKE_OCR = """import sys
image = sys.stdin.buffer.read()
assert sys.argv[1:3] == ["stdin", "stdout"] and sys.argv[3] == "-l", sys.argv
if not image.startswith(b"\\x89PNG") and not image.startswith(b"\\xff\\xd8"):
    sys.exit(2)
print(f"Factura escaneada ({sys.argv[4]}, {len(image) > 100})")
"""


@pytest.fixture
def ocr(tmp_path) -> OcrConfig:
    script = tmp_path / "fake_ocr.py"
    script.write_text(FAKE_OCR)
    return OcrConfig(argv=[sys.executable, str(script)], max_pages=2, timeout_s=30)


def scanned_pdf(pages: int = 1) -> bytes:
    images = [Image.new("RGB", (200, 120), "white") for _ in range(pages)]
    buf = io.BytesIO()
    images[0].save(buf, "PDF", save_all=True, append_images=images[1:])
    return buf.getvalue()


def test_scanned_pages_need_ocr_enabled(ocr):
    with pytest.raises(DocumentError, match="enable OCR with MAD_OCR_ENABLED"):
        pdf_text(scanned_pdf())
    text = pdf_text(scanned_pdf(2), ocr)
    assert text.count("(OCR: texto reconocido de una imagen)") == 2
    assert "## Página 2 (OCR" in text and "Factura escaneada (spa+eng, True)" in text
    with pytest.raises(DocumentError, match="more than 2 scanned pages"):
        pdf_text(scanned_pdf(3), ocr)


def test_decode_passes_ocr_and_the_program_is_checked(ocr, tmp_path):
    data = base64.b64encode(scanned_pdf()).decode()
    assert "Factura escaneada" in decode(data, "application/pdf", ocr).text
    with pytest.raises(DocumentError, match="not installed"):
        run_ocr(b"\x89PNG", OcrConfig(argv=[str(tmp_path / "missing-ocr")]))
    with pytest.raises(DocumentError, match="invalid OCR languages"):
        run_ocr(b"\x89PNG", OcrConfig(argv=ocr.argv, languages="spa; rm -rf /"))
    with pytest.raises(DocumentError, match="could not read"):
        run_ocr(b"not an image", ocr)


def test_a_photo_of_a_document_becomes_knowledge_with_ocr(ocr, tmp_path):
    import httpx
    from fastapi.testclient import TestClient
    from qdrant_client import AsyncQdrantClient

    from mad_api.config import Endpoint, Settings
    from mad_api.main import build_services, create_app

    from .conftest import POOL, FakeRunner, Pool

    settings = Settings(database_url=f"sqlite:///{tmp_path / 'a.db'}", guard=Endpoint(url=POOL, model="mad-guard"))
    svc = build_services(
        settings,
        tmp_path / "artifacts",
        http=httpx.AsyncClient(transport=httpx.MockTransport(Pool().handler)),
        qdrant=AsyncQdrantClient(location=":memory:"),
        runner=FakeRunner(),
    )
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), "white").save(buf, "PNG")
    photo = {"name": "factura.png", "data": base64.b64encode(buf.getvalue()).decode(), "mimeType": "image/png"}
    with TestClient(create_app(svc)) as c:
        dept = svc.store.create_department("Ventas")
        _, token = svc.store.create_employee(dept.id, "Ana", role="admin")
        h = {"Authorization": f"Bearer {token}"}
        refused = c.post("/v1/kb/documents", headers=h, json=photo)
        assert refused.status_code == 422 and "not images" in refused.json()["detail"]
        svc.settings.ocr_enabled, svc.settings.ocr_command = True, sys.executable
        script = tmp_path / "fake_ocr.py"
        script.write_text(FAKE_OCR)
        # ocr_command is the program; the fake needs its script as first argument.
        import mad_api.api.kb as kb_api

        original = kb_api.ocr_from_settings
        kb_api.ocr_from_settings = lambda s: OcrConfig(argv=[sys.executable, str(script)])
        try:
            r = c.post("/v1/kb/documents", headers=h, json=photo)
        finally:
            kb_api.ocr_from_settings = original
        assert r.status_code == 200, r.text
        hit = c.post("/v1/kb/search", headers=h, json={"query": "factura escaneada"}).json()
        assert hit and "OCR: texto reconocido" in hit[0]["chunk"]["text"]
        svc.store.engine.dispose()
