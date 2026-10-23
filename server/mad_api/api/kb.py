"""The department's knowledge base: documents with provenance, search and audit."""

from __future__ import annotations

import asyncio
import hashlib
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from .. import metrics
from ..documents import DocumentError, ocr_from_settings, run_ocr
from ..documents import decode as decode_file
from ..policy import can_delete_document, can_write_kb
from ..store import Employee
from .deps import Api
from .schemas import (
    MAX_DOC_CHARS,
    DocumentIn,
    SearchIn,
)


def build_router(api: Api) -> APIRouter:
    router = APIRouter()
    svc, employee = api.svc, api.employee

    @router.get("/v1/kb")
    async def kb_list(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        s = svc()
        dept = s.store.department(emp.department_id)
        docs = s.store.documents_of(emp.department_id)
        return [
            {
                "id": f"dept-{emp.department_id}",
                "name": dept.name if dept else emp.department_id,
                "kind": "project",
                "root": "",
                "files": len(docs),
                "chunks": sum(d.chunks for d in docs),
                "semantic": s.kb.semantic,
                "embedModel": s.settings.embed.model if s.kb.semantic and s.settings.embed else None,
                "updatedAt": max((d.updated_at for d in docs), default=0),
                "skipped": 0,
                "truncated": False,
                "progress": None,
                "canWrite": can_write_kb(emp.role, s.brain.kb_write_role(emp.department_id)),
            }
        ]

    @router.get("/v1/kb/documents")
    def kb_documents(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        return [
            {
                "id": d.id,
                "name": d.name,
                "chunks": d.chunks,
                "updatedAt": d.updated_at,
                "uploadedBy": d.uploaded_by,
                "trust": d.trust,
                "sha256": d.sha256,
                "canDelete": can_delete_document(emp.role, emp.id, d.uploaded_by),
            }
            for d in svc().store.documents_of(emp.department_id)
        ]

    @router.post("/v1/kb/documents")
    async def kb_upload(body: DocumentIn, emp: Employee = Depends(employee)) -> dict[str, Any]:
        s = svc()
        if not can_write_kb(emp.role, s.brain.kb_write_role(emp.department_id)):
            raise HTTPException(403, "only department admins can upload documents")
        # Uploading under an existing name replaces that document: same rule as deleting it.
        existing = s.store.document(emp.department_id, s.store.document_id(emp.department_id, body.name))
        if existing is not None and not can_delete_document(emp.role, emp.id, existing.uploaded_by):
            raise HTTPException(403, "a document with this name belongs to someone else; use another name")
        if body.data:
            try:
                # PDF and DOCX parsing is CPU work: off the event loop.
                ocr = ocr_from_settings(s.settings)
                decoded = await asyncio.to_thread(decode_file, body.data, body.mime_type, ocr)
                if decoded.kind == "image" and ocr is not None:
                    # A photo or scan of a document: its text, marked as recognized.
                    read = await asyncio.to_thread(run_ocr, decoded.data, ocr)
                    decoded.kind, decoded.text = "text", f"(OCR: texto reconocido de una imagen)\n\n{read}"
            except DocumentError as e:
                raise HTTPException(422, str(e)) from e
            if decoded.kind != "text":
                raise HTTPException(422, "the knowledge base takes documents (PDF, DOCX, text), not images")
            body.text = decoded.text
        if not body.text.strip():
            raise HTTPException(422, "the document is empty")
        if len(body.text) > MAX_DOC_CHARS:
            raise HTTPException(413, "document too large")
        if s.settings.kb_guard:
            verdict = await s.guard.check_input(f"Document {body.name}:\n{body.text}")
            metrics.GUARD.labels("document", "safe" if verdict.safe else verdict.reason).inc()
            if not verdict.safe:
                api.kb_audit(
                    emp, "guard", f"upload {body.name!r} blocked: {verdict.reason} {','.join(verdict.categories)}"
                )
                reason = (
                    "the Safety Guard could not give a verdict"
                    if verdict.reason != "unsafe"
                    else f"blocked by the Safety Guard ({', '.join(verdict.categories) or 'unsafe content'})"
                )
                raise HTTPException(422, f"document {reason}")
        digest = hashlib.sha256(body.text.encode()).hexdigest()
        trust = "trusted" if emp.role == "admin" else "member"
        doc_id = s.store.upsert_document(emp.department_id, body.name, 0, emp.id, digest, trust)
        n = await s.kb.ingest(emp.department_id, doc_id, body.name, body.text, emp.id, trust)
        s.store.upsert_document(emp.department_id, body.name, n, emp.id, digest, trust)
        api.kb_audit(emp, "kb", f"upload {body.name!r} sha256={digest} chunks={n} trust={trust}")
        if existing is not None and existing.sha256 != digest and s.memory is not None:
            # New content: what MAD learned from the previous version no longer stands.
            revoked = await s.memory.forget_derived(
                emp.department_id, doc_id, actor=emp.id, reason=f"document {body.name!r} replaced"
            )
            if revoked:
                api.kb_audit(emp, "kb", f"{revoked} memories derived from {body.name!r} revoked")
        return {"id": doc_id, "chunks": n, "sha256": digest, "trust": trust}

    @router.delete("/v1/kb/documents/{doc_id}")
    async def kb_delete(doc_id: str, emp: Employee = Depends(employee)) -> dict[str, bool]:
        s = svc()
        doc = s.store.document(emp.department_id, doc_id)
        if doc is None:
            raise HTTPException(404, "document not found")
        if not can_delete_document(emp.role, emp.id, doc.uploaded_by):
            raise HTTPException(403, "only the uploader or a department admin can delete this document")
        s.store.delete_document(emp.department_id, doc_id)
        await s.kb.delete_document(emp.department_id, doc_id)
        api.kb_audit(emp, "kb", f"delete {doc.name!r} sha256={doc.sha256}")
        if s.memory is not None:
            revoked = await s.memory.forget_derived(
                emp.department_id, doc_id, actor=emp.id, reason=f"document {doc.name!r} deleted"
            )
            if revoked:
                api.kb_audit(emp, "kb", f"{revoked} memories derived from {doc.name!r} revoked")
        return {"ok": True}

    @router.post("/v1/kb/search")
    async def kb_search(body: SearchIn, emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        s = svc()
        dept = s.store.department(emp.department_id)
        hits = await s.kb.search(emp.department_id, body.query, body.k, collection_name=dept.name if dept else "")
        return [h.dump() for h in hits]

    @router.get("/v1/kb/audit")
    def kb_audit_list(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        return svc().store.audit_of(f"kb-{emp.department_id}")

    return router
