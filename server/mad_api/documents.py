"""Attachments and knowledge base files beyond plain text (phase 11.4): PDF and DOCX become
text; PNG, JPEG and WebP images stay as images for the vision agent. Everything is decoded and
checked here, with size limits, before it reaches a model, the knowledge base or the disk.

OCR (P5-08, MAD_OCR_ENABLED): pages of a PDF without a text layer are rendered and read by the
operator's OCR program (Tesseract), run without a shell, bounded in pages and time; the text says
which pages came from OCR. Off by default, and an error when enabled but not installed.
"""

from __future__ import annotations

import base64
import binascii
import io
import re
import shutil
import subprocess
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree

MAX_FILE_BYTES = 20_000_000
MAX_IMAGE_BYTES = 4_000_000
MAX_PDF_PAGES = 300
IMAGE_TYPES = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}
DOC_TYPES = {
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "text/plain",
    "text/markdown",
}
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class DocumentError(Exception):
    pass


@dataclass(frozen=True)
class OcrConfig:
    """`argv`: the OCR program and its fixed arguments; MAD appends `stdin stdout -l <languages>`."""

    argv: list[str] = field(default_factory=lambda: ["tesseract"])
    languages: str = "spa+eng"
    max_pages: int = 30
    timeout_s: int = 60
    resolution: int = 200


def ocr_from_settings(settings) -> OcrConfig | None:
    if not settings.ocr_enabled:
        return None
    return OcrConfig(argv=[settings.ocr_command], languages=settings.ocr_languages, max_pages=settings.ocr_max_pages)


def run_ocr(image: bytes, ocr: OcrConfig) -> str:
    """The text the OCR program reads in an image (PNG/JPEG bytes on its stdin)."""
    program = shutil.which(ocr.argv[0]) or (ocr.argv[0] if Path(ocr.argv[0]).is_file() else None)
    if program is None:
        raise DocumentError("OCR is enabled but its program is not installed (MAD_OCR_COMMAND)")
    if not re.fullmatch(r"[A-Za-z_+]{2,60}", ocr.languages):
        raise DocumentError("invalid OCR languages")
    try:
        done = subprocess.run(  # noqa: S603 - argv from the operator's settings, no shell
            [program, *ocr.argv[1:], "stdin", "stdout", "-l", ocr.languages],
            input=image,
            capture_output=True,
            timeout=ocr.timeout_s,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise DocumentError(f"OCR failed ({type(e).__name__})") from e
    if done.returncode != 0:
        raise DocumentError("OCR could not read the page")
    return done.stdout.decode("utf-8", errors="replace").strip()


@dataclass
class Decoded:
    kind: str  # text | image
    text: str = ""
    data: bytes = b""
    mime_type: str = ""


def sniff(data: bytes) -> str | None:
    """The real type from the first bytes (the declared type is not trusted)."""
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                if "word/document.xml" in z.namelist():
                    return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        except zipfile.BadZipFile:
            return None
    return None


def b64decode(data: str) -> bytes:
    data = data.split(",", 1)[1] if data.startswith("data:") else data
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError) as e:
        raise DocumentError("the file is not valid base64") from e
    if len(raw) > MAX_FILE_BYTES:
        raise DocumentError(f"the file is larger than {MAX_FILE_BYTES // 1_000_000} MB")
    return raw


def pdf_text(data: bytes, ocr: OcrConfig | None = None) -> str:
    import pdfplumber

    pages: list[str] = []
    scanned = 0
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            if len(pdf.pages) > MAX_PDF_PAGES:
                raise DocumentError(f"the PDF has more than {MAX_PDF_PAGES} pages")
            for n, page in enumerate(pdf.pages, start=1):
                text = (page.extract_text() or "").strip()
                if text:
                    pages.append(f"## Página {n}\n\n{text}")
                elif ocr is not None:
                    scanned += 1
                    if scanned > ocr.max_pages:
                        raise DocumentError(f"the PDF has more than {ocr.max_pages} scanned pages (MAD_OCR_MAX_PAGES)")
                    buf = io.BytesIO()
                    page.to_image(resolution=ocr.resolution).original.save(buf, "PNG")
                    read = run_ocr(buf.getvalue(), ocr)
                    if read:
                        pages.append(f"## Página {n} (OCR: texto reconocido de una imagen)\n\n{read}")
    except DocumentError:
        raise
    except Exception as e:
        raise DocumentError(f"the PDF could not be read ({type(e).__name__})") from e
    if not pages:
        if ocr is None:
            raise DocumentError("the PDF has no text layer (enable OCR with MAD_OCR_ENABLED to read scanned pages)")
        raise DocumentError("OCR found no text in the PDF")
    return "\n\n".join(pages)


def docx_text(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            info = z.getinfo("word/document.xml")
            if info.file_size > 50_000_000:
                raise DocumentError("the document is too large")
            xml = z.read(info)
    except (zipfile.BadZipFile, KeyError) as e:
        raise DocumentError("the DOCX could not be read") from e
    root = ElementTree.fromstring(xml)  # noqa: S314
    lines: list[str] = []
    for p in root.iter(f"{_W}p"):
        style = p.find(f"{_W}pPr/{_W}pStyle")
        text = "".join(t.text or "" for t in p.iter(f"{_W}t")).strip()
        if not text:
            continue
        level = re.match(r"Heading(\d)", style.get(f"{_W}val", "")) if style is not None else None
        lines.append(f"{'#' * int(level.group(1))} {text}" if level else text)
    if not lines:
        raise DocumentError("the DOCX has no text")
    return "\n\n".join(lines)


def decode(data_b64: str, declared: str | None = None, ocr: OcrConfig | None = None) -> Decoded:
    """Text or image from a base64 file. The content decides the type, not the name."""
    raw = b64decode(data_b64)
    kind = sniff(raw)
    if kind in IMAGE_TYPES:
        if len(raw) > MAX_IMAGE_BYTES:
            raise DocumentError(f"images are limited to {MAX_IMAGE_BYTES // 1_000_000} MB")
        return Decoded("image", data=raw, mime_type=kind)
    if kind == "application/pdf":
        return Decoded("text", text=pdf_text(raw, ocr), mime_type=kind)
    if kind is not None and kind.endswith("document"):
        return Decoded("text", text=docx_text(raw), mime_type=kind)
    if declared in ("text/plain", "text/markdown"):
        try:
            return Decoded("text", text=raw.decode("utf-8"), mime_type=declared)
        except UnicodeDecodeError as e:
            raise DocumentError("the text file is not UTF-8") from e
    raise DocumentError("unsupported file: send PDF, DOCX, plain text, PNG, JPEG or WebP")
