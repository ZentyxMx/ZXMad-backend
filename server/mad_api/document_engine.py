"""Document Engine of MAD 3.0 (Bloque D): the model writes structured content (`DocumentSpec`), the
engine renders the real file. A document is not done until the file opens again: every render is
read back with an independent reader (python-docx, openpyxl, python-pptx, pdfplumber) before it
is stored. Files are versioned per document and belong to one employee.

PDF is written by a small writer here (text, headings, lists and tables as text rows in Helvetica /
WinAnsi, several pages); it is meant for reports, not for layout-faithful conversions (those would
go through LibreOffice in its own container, ADR-009).
"""

from __future__ import annotations

import csv
import hashlib
import io
import textwrap
import uuid
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from .models import now_ms
from .store import DocumentVersionRow, GeneratedDocumentRow, Store

Format = Literal["docx", "xlsx", "pptx", "pdf", "md", "csv", "txt"]
MEDIA_TYPES: dict[str, str] = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "pdf": "application/pdf",
    "md": "text/markdown; charset=utf-8",
    "csv": "text/csv; charset=utf-8",
    "txt": "text/plain; charset=utf-8",
}
Cell = str | int | float | None


class DocumentError(Exception):
    pass


class Table(BaseModel):
    model_config = ConfigDict(extra="forbid")
    columns: list[str] = Field(min_length=1, max_length=20)
    rows: list[list[Cell]] = Field(default_factory=list, max_length=2_000)


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")
    heading: str = Field(min_length=1, max_length=200)
    text: list[str] = Field(default_factory=list, max_length=50)
    bullets: list[str] = Field(default_factory=list, max_length=50)
    table: Table | None = None


class DocumentSpec(BaseModel):
    """What the model produces; the engine never takes formatting code or file paths from it."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, populate_by_name=True)
    title: str = Field(min_length=1, max_length=200)
    format: Format
    subtitle: str = Field(default="", max_length=300)
    sections: list[Section] = Field(min_length=1, max_length=60)
    document_id: str | None = Field(default=None, alias="documentId", description="A new version of this document")


# ---- renderers ----------------------------------------------------------------------------------


def _cell(value: Cell) -> str:
    return "" if value is None else str(value)


def render_docx(spec: DocumentSpec) -> bytes:
    from docx import Document

    doc = Document()
    doc.core_properties.title = spec.title
    doc.add_heading(spec.title, level=0)
    if spec.subtitle:
        doc.add_paragraph(spec.subtitle).italic = True
    for sec in spec.sections:
        doc.add_heading(sec.heading, level=1)
        for para in sec.text:
            doc.add_paragraph(para)
        for item in sec.bullets:
            doc.add_paragraph(item, style="List Bullet")
        if sec.table:
            table = doc.add_table(rows=1, cols=len(sec.table.columns))
            table.style = "Table Grid"
            for i, name in enumerate(sec.table.columns):
                table.rows[0].cells[i].text = name
            for row in sec.table.rows:
                cells = table.add_row().cells
                for i in range(len(sec.table.columns)):
                    cells[i].text = _cell(row[i]) if i < len(row) else ""
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def _sheet_name(name: str, used: set[str]) -> str:
    base = "".join(c for c in name if c not in "[]:*?/\\")[:28] or "Hoja"
    candidate, n = base, 2
    while candidate.lower() in used:
        candidate, n = f"{base[:25]} {n}", n + 1
    used.add(candidate.lower())
    return candidate


def render_xlsx(spec: DocumentSpec) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    wb.properties.title = spec.title
    summary = wb.active
    summary.title = "Resumen"
    summary.append([spec.title])
    summary["A1"].font = Font(bold=True, size=14)
    if spec.subtitle:
        summary.append([spec.subtitle])
    used = {"resumen"}
    for sec in spec.sections:
        summary.append([])
        summary.append([sec.heading])
        summary.cell(row=summary.max_row, column=1).font = Font(bold=True)
        for line in [*sec.text, *(f"• {b}" for b in sec.bullets)]:
            summary.append([line])
        if sec.table:
            ws = wb.create_sheet(_sheet_name(sec.heading, used))
            ws.append(sec.table.columns)
            for c in ws[1]:
                c.font = Font(bold=True)
            for row in sec.table.rows:
                ws.append([row[i] if i < len(row) else None for i in range(len(sec.table.columns))])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def render_pptx(spec: DocumentSpec) -> bytes:
    from pptx import Presentation
    from pptx.util import Inches, Pt

    prs = Presentation()
    prs.core_properties.title = spec.title
    first = prs.slides.add_slide(prs.slide_layouts[0])
    first.shapes.title.text = spec.title
    first.placeholders[1].text = spec.subtitle
    for sec in spec.sections:
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = sec.heading
        body = slide.placeholders[1].text_frame
        lines = [*sec.text, *sec.bullets]
        body.text = lines[0] if lines else ""
        for line in lines[1:]:
            body.add_paragraph().text = line
        if sec.table:
            rows = min(len(sec.table.rows), 15) + 1
            shape = slide.shapes.add_table(
                rows, len(sec.table.columns), Inches(0.5), Inches(4.2), Inches(9), Inches(0.3 * rows)
            )
            for i, name in enumerate(sec.table.columns):
                shape.table.cell(0, i).text = name
            for r, row in enumerate(sec.table.rows[: rows - 1], start=1):
                for i in range(len(sec.table.columns)):
                    cell = shape.table.cell(r, i)
                    cell.text = _cell(row[i]) if i < len(row) else ""
                    cell.text_frame.paragraphs[0].font.size = Pt(10)
    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


def _pdf_text(s: str) -> str:
    raw = s.encode("cp1252", errors="replace").decode("latin-1")
    return raw.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def render_pdf(spec: DocumentSpec) -> bytes:
    """A4, Helvetica (WinAnsi, so Spanish accents print), wrapped text and page breaks."""
    width, height, margin = 595, 842, 56
    lines: list[tuple[str, int, bool]] = [(spec.title, 18, True)]
    if spec.subtitle:
        lines.append((spec.subtitle, 11, False))
    for sec in spec.sections:
        lines.append(("", 6, False))
        lines.append((sec.heading, 13, True))
        for para in sec.text:
            lines += [(chunk, 11, False) for chunk in textwrap.wrap(para, 88) or [""]]
        for item in sec.bullets:
            wrapped = textwrap.wrap(item, 84) or [""]
            lines.append(("- " + wrapped[0], 11, False))
            lines += [("  " + chunk, 11, False) for chunk in wrapped[1:]]
        if sec.table:
            lines.append((" | ".join(sec.table.columns), 10, True))
            for row in sec.table.rows:
                text = " | ".join(_cell(row[i]) if i < len(row) else "" for i in range(len(sec.table.columns)))
                lines += [(chunk, 10, False) for chunk in textwrap.wrap(text, 96) or [""]]
    pages: list[list[str]] = [[]]
    y = height - margin
    for text, size, bold in lines:
        step = size + 6
        if y - step < margin:
            pages.append([])
            y = height - margin
        y -= step
        if text:
            pages[-1].append(f"BT /{'F2' if bold else 'F1'} {size} Tf {margin} {y} Td ({_pdf_text(text)}) Tj ET")
    objects: list[bytes] = []

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    font = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    bold = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
    pages_id = len(objects) + 1 + 2 * len(pages)
    kids = []
    for ops in pages:
        stream = "\n".join(ops).encode("latin-1")
        content = add(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        kids.append(
            add(
                b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 %d %d] /Contents %d 0 R "
                b"/Resources << /Font << /F1 %d 0 R /F2 %d 0 R >> >> >>"
                % (pages_id, width, height, content, font, bold)
            )
        )
    assert (
        add(b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(b"%d 0 R" % k for k in kids), len(kids)))
        == pages_id
    )
    title = _pdf_text(spec.title).encode("latin-1")
    info = add(b"<< /Title (" + title + b") /Producer (MAD Document Engine) >>")
    catalog = add(b"<< /Type /Catalog /Pages %d 0 R >>" % pages_id)
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for n, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % n + body + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    for off in offsets:
        out.write(b"%010d 00000 n \n" % off)
    out.write(
        b"trailer\n<< /Size %d /Root %d 0 R /Info %d 0 R >>\nstartxref\n%d\n%%%%EOF\n"
        % (len(objects) + 1, catalog, info, xref)
    )
    return out.getvalue()


def render_md(spec: DocumentSpec) -> bytes:
    out = [f"# {spec.title}", ""]
    if spec.subtitle:
        out += [f"_{spec.subtitle}_", ""]
    for sec in spec.sections:
        out += [f"## {sec.heading}", ""]
        out += [p for para in sec.text for p in (para, "")]
        out += [f"- {b}" for b in sec.bullets] + ([""] if sec.bullets else [])
        if sec.table:
            cols = sec.table.columns
            esc = lambda v: _cell(v).replace("|", "\\|").replace("\n", " ")  # noqa: E731
            out += ["| " + " | ".join(esc(c) for c in cols) + " |", "|" + "---|" * len(cols)]
            out += [
                "| " + " | ".join(esc(r[i] if i < len(r) else "") for i in range(len(cols))) + " |"
                for r in sec.table.rows
            ]
            out.append("")
    return "\n".join(out).encode("utf-8")


def render_csv(spec: DocumentSpec) -> bytes:
    table = next((s.table for s in spec.sections if s.table), None)
    if table is None:
        raise DocumentError("a CSV needs a section with a table")
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(table.columns)
    for row in table.rows:
        w.writerow([_cell(row[i]) if i < len(row) else "" for i in range(len(table.columns))])
    return out.getvalue().encode("utf-8")


def render_txt(spec: DocumentSpec) -> bytes:
    out = [spec.title, "=" * len(spec.title)]
    if spec.subtitle:
        out.append(spec.subtitle)
    for sec in spec.sections:
        out += ["", sec.heading, "-" * len(sec.heading), *sec.text, *(f"- {b}" for b in sec.bullets)]
        if sec.table:
            out.append(" | ".join(sec.table.columns))
            out += [" | ".join(_cell(v) for v in row) for row in sec.table.rows]
    return "\n".join(out).encode("utf-8")


RENDERERS = {
    "docx": render_docx,
    "xlsx": render_xlsx,
    "pptx": render_pptx,
    "pdf": render_pdf,
    "md": render_md,
    "csv": render_csv,
    "txt": render_txt,
}


def validate(data: bytes, fmt: str, title: str) -> dict[str, int]:
    """Opens the file again with an independent reader; raises DocumentError if it does not open
    or lost its content. Returns what it found (pages, paragraphs, sheets, slides…)."""
    try:
        if fmt == "docx":
            from docx import Document

            doc = Document(io.BytesIO(data))
            texts = [p.text for p in doc.paragraphs]
            if title not in texts:
                raise DocumentError("title missing after reopening")
            return {"paragraphs": len(texts), "tables": len(doc.tables)}
        if fmt == "xlsx":
            from openpyxl import load_workbook

            wb = load_workbook(io.BytesIO(data), read_only=True)
            if wb["Resumen"]["A1"].value != title:
                raise DocumentError("title missing after reopening")
            return {"sheets": len(wb.sheetnames)}
        if fmt == "pptx":
            from pptx import Presentation

            prs = Presentation(io.BytesIO(data))
            if prs.slides[0].shapes.title.text != title:
                raise DocumentError("title missing after reopening")
            return {"slides": len(prs.slides)}
        if fmt == "pdf":
            import pdfplumber

            with pdfplumber.open(io.BytesIO(data)) as pdf:
                first = pdf.pages[0].extract_text() or ""
                pages = len(pdf.pages)
            if title.encode("cp1252", errors="replace").decode("cp1252")[:40] not in first:
                raise DocumentError("title missing after reopening")
            return {"pages": pages}
        text = data.decode("utf-8")
        if fmt in ("md", "txt") and title not in text:
            raise DocumentError("title missing after reopening")
        return {"lines": text.count("\n") + 1}
    except DocumentError:
        raise
    except Exception as e:
        raise DocumentError(f"the generated {fmt} does not open: {type(e).__name__}") from e


# ---- storage ------------------------------------------------------------------------------------


def _view(doc: GeneratedDocumentRow, versions: list[DocumentVersionRow]) -> dict:
    return {
        "id": doc.id,
        "title": doc.title,
        "format": doc.format,
        "currentVersion": doc.current_version,
        "createdAt": doc.created_at,
        "updatedAt": doc.updated_at,
        "versions": [
            {
                "version": v.version,
                "size": v.size,
                "sha256": v.sha256,
                "createdAt": v.created_at,
                "goalId": v.goal_id,
                "check": v.check,
                "url": f"/v1/documents/{doc.id}/versions/{v.version}/content",
            }
            for v in versions
        ],
    }


class DocumentEngine:
    def __init__(self, store: Store, root: Path):
        self.store = store
        self.root = root

    def generate(self, owner_id: str, department_id: str, spec: DocumentSpec, goal_id: str | None = None) -> dict:
        data = RENDERERS[spec.format](spec)
        check = validate(data, spec.format, spec.title)
        now = now_ms()
        with self.store.session.begin() as s:
            if spec.document_id:
                doc = s.get(GeneratedDocumentRow, spec.document_id)
                if doc is None or doc.owner_id != owner_id or doc.department_id != department_id:
                    raise DocumentError("document not found")
                if doc.format != spec.format:
                    raise DocumentError(f"this document is {doc.format}; a new format is a new document")
                doc.current_version += 1
                doc.title, doc.updated_at = spec.title, now
            else:
                doc = GeneratedDocumentRow(
                    id=f"doc-{uuid.uuid4().hex[:16]}",
                    owner_id=owner_id,
                    department_id=department_id,
                    title=spec.title,
                    format=spec.format,
                    current_version=1,
                    created_at=now,
                    updated_at=now,
                )
                s.add(doc)
            # Ids are ours (never the model's), so the path cannot leave the root.
            path = self.root / "documents" / owner_id / doc.id / f"v{doc.current_version}.{spec.format}"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            s.add(
                DocumentVersionRow(
                    document_id=doc.id,
                    version=doc.current_version,
                    path=str(path.relative_to(self.root)),
                    sha256=hashlib.sha256(data).hexdigest(),
                    size=len(data),
                    goal_id=goal_id,
                    check=check,
                    created_at=now,
                )
            )
            doc_id = doc.id
        return self.get(owner_id, department_id, doc_id)

    def list(self, owner_id: str, department_id: str, limit: int = 50) -> list[dict]:
        with self.store.session() as s:
            docs = list(
                s.scalars(
                    select(GeneratedDocumentRow)
                    .where(
                        GeneratedDocumentRow.owner_id == owner_id, GeneratedDocumentRow.department_id == department_id
                    )
                    .order_by(GeneratedDocumentRow.updated_at.desc())
                    .limit(limit)
                )
            )
        return [_view(d, []) for d in docs]

    def get(self, owner_id: str, department_id: str, doc_id: str) -> dict:
        with self.store.session() as s:
            doc = s.get(GeneratedDocumentRow, doc_id)
            if doc is None or doc.owner_id != owner_id or doc.department_id != department_id:
                raise DocumentError("document not found")
            versions = list(
                s.scalars(
                    select(DocumentVersionRow)
                    .where(DocumentVersionRow.document_id == doc_id)
                    .order_by(DocumentVersionRow.version)
                )
            )
        return _view(doc, versions)

    def content(self, owner_id: str, department_id: str, doc_id: str, version: int) -> tuple[bytes, str, str]:
        doc = self.get(owner_id, department_id, doc_id)
        with self.store.session() as s:
            row = s.get(DocumentVersionRow, (doc_id, version))
        if row is None:
            raise DocumentError("version not found")
        data = (self.root / row.path).read_bytes()
        if hashlib.sha256(data).hexdigest() != row.sha256:
            raise DocumentError("the stored file changed after it was generated")
        safe = "".join(c if c.isalnum() or c in " -_" else "_" for c in doc["title"])[:80].strip() or "documento"
        return data, MEDIA_TYPES[doc["format"]], f"{safe} v{version}.{doc['format']}"
