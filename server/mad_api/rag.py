"""Departmental knowledge base on Qdrant (verified against Qdrant v1.19.1, 2026-10-04).

One collection partitioned by department (`tenant_id` payload with an `is_tenant` index, as
Qdrant recommends). The server always applies the tenant filter: Qdrant is never exposed to
clients. Hybrid search: a sparse BM25-style vector (MAD's tokenizer, IDF applied by Qdrant
with `modifier: idf`) plus an optional dense vector from the embedding model, fused with RRF.
"""

from __future__ import annotations

import math
import uuid
import zlib
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from qdrant_client import AsyncQdrantClient, models

from .text import chunk_file, tokenize

SPARSE = "bm25"
DENSE = "dense"
PER_SOURCE = 40

# (texts, kind): kind is "passage" when indexing and "query" when searching.
Embed = Callable[[list[str], str], Awaitable[list[list[float]]]]


def sparse_vector(text: str, query: bool = False) -> models.SparseVector:
    counts = Counter(tokenize(text))
    indices: list[int] = []
    values: list[float] = []
    for term, tf in sorted(counts.items()):
        indices.append(zlib.crc32(term.encode()) & 0x7FFFFFFF)
        values.append(1.0 if query else 1.0 + math.log(tf))
    # Hash collisions merge terms; keep indices unique as Qdrant requires.
    merged: dict[int, float] = {}
    for i, v in zip(indices, values, strict=True):
        merged[i] = merged.get(i, 0.0) + v
    return models.SparseVector(indices=list(merged.keys()), values=list(merged.values()))


@dataclass
class Hit:
    collection: str
    collection_name: str
    source: str
    start_line: int
    end_line: int
    heading: str | None
    text: str
    score: float
    lexical: bool
    semantic: bool
    doc_id: str = ""
    trust: str = "member"
    retrieved_at: int | None = None

    def dump(self) -> dict:
        return {
            "collection": self.collection,
            "collectionName": self.collection_name,
            "chunk": {
                "source": self.source,
                "startLine": self.start_line,
                "endLine": self.end_line,
                "heading": self.heading,
                "text": self.text,
            },
            "score": self.score,
            "lexical": self.lexical,
            "semantic": self.semantic,
            "docId": self.doc_id,
            "trust": self.trust,
        }


class KnowledgeBase:
    def __init__(self, client: AsyncQdrantClient, collection: str, embed: Embed | None = None, dims: int | None = None):
        self.client = client
        self.collection = collection
        self.embed = embed
        self.dims = dims

    @property
    def semantic(self) -> bool:
        return self.embed is not None and self.dims is not None

    async def ensure(self) -> None:
        if await self.client.collection_exists(self.collection):
            return
        await self.client.create_collection(
            self.collection,
            vectors_config={DENSE: models.VectorParams(size=self.dims, distance=models.Distance.COSINE)}
            if self.semantic
            else {},
            sparse_vectors_config={SPARSE: models.SparseVectorParams(modifier=models.Modifier.IDF)},
        )
        await self.client.create_payload_index(
            self.collection,
            "tenant_id",
            field_schema=models.KeywordIndexParams(type=models.KeywordIndexType.KEYWORD, is_tenant=True),
        )
        await self.client.create_payload_index(self.collection, "doc_id", field_schema=models.PayloadSchemaType.KEYWORD)

    def _tenant(self, department: str, doc_id: str | None = None) -> models.Filter:
        must: list[models.Condition] = [
            models.FieldCondition(key="tenant_id", match=models.MatchValue(value=department))
        ]
        if doc_id is not None:
            must.append(models.FieldCondition(key="doc_id", match=models.MatchValue(value=doc_id)))
        return models.Filter(must=must)

    async def ingest(
        self, department: str, doc_id: str, name: str, text: str, uploaded_by: str = "", trust: str = "member"
    ) -> int:
        """(Re)indexes one document of a department with its provenance. Returns the number of chunks."""
        await self.ensure()
        await self.client.delete(
            self.collection, points_selector=models.FilterSelector(filter=self._tenant(department, doc_id))
        )
        chunks = chunk_file(name, text)
        if not chunks:
            return 0
        texts = [c.indexed_text() for c in chunks]
        dense: list[list[float]] = []
        if self.semantic and self.embed is not None:
            for i in range(0, len(texts), 32):
                dense.extend(await self.embed(texts[i : i + 32], "passage"))
        points = []
        for i, c in enumerate(chunks):
            vector: dict = {SPARSE: sparse_vector(texts[i])}
            if dense:
                vector[DENSE] = dense[i]
            points.append(
                models.PointStruct(
                    id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{department}/{doc_id}/{i}")),
                    vector=vector,
                    payload={
                        "tenant_id": department,
                        "doc_id": doc_id,
                        "doc_name": name,
                        "source": c.source,
                        "heading": c.heading,
                        "start_line": c.start_line,
                        "end_line": c.end_line,
                        "text": c.text,
                        "uploaded_by": uploaded_by,
                        "trust": trust,
                    },
                )
            )
        for i in range(0, len(points), 128):
            await self.client.upsert(self.collection, points=points[i : i + 128], wait=True)
        return len(points)

    async def delete_document(self, department: str, doc_id: str) -> None:
        if await self.client.collection_exists(self.collection):
            await self.client.delete(
                self.collection, points_selector=models.FilterSelector(filter=self._tenant(department, doc_id))
            )

    async def count(self, department: str) -> int:
        if not await self.client.collection_exists(self.collection):
            return 0
        return (await self.client.count(self.collection, count_filter=self._tenant(department), exact=True)).count

    async def search(self, department: str, query: str, k: int = 6, collection_name: str = "") -> list[Hit]:
        if not query.strip() or not await self.client.collection_exists(self.collection):
            return []
        k = max(1, min(k, 30))
        tenant = self._tenant(department)
        sparse_q = sparse_vector(query, query=True)
        prefetch = [models.Prefetch(query=sparse_q, using=SPARSE, limit=PER_SOURCE, filter=tenant)]
        if self.semantic and self.embed is not None:
            dense_q = (await self.embed([query], "query"))[0]
            prefetch.append(models.Prefetch(query=dense_q, using=DENSE, limit=PER_SOURCE, filter=tenant))
        result = await self.client.query_points(
            self.collection,
            prefetch=prefetch,
            query=models.FusionQuery(fusion=models.Fusion.RRF),
            query_filter=tenant,
            limit=k * 2,
            with_payload=True,
        )
        hits: list[Hit] = []
        for p in result.points:
            pl = p.payload or {}
            hit = Hit(
                collection=f"dept-{department}",
                collection_name=collection_name or department,
                source=str(pl.get("source", "")),
                start_line=int(pl.get("start_line", 0)),
                end_line=int(pl.get("end_line", 0)),
                heading=pl.get("heading"),
                text=str(pl.get("text", "")),
                score=float(p.score),
                lexical=True,
                semantic=self.semantic,
                doc_id=str(pl.get("doc_id", "")),
                trust=str(pl.get("trust", "member")),
            )
            overlaps = any(
                h.source == hit.source
                and hit.start_line <= h.end_line
                and h.start_line <= hit.end_line
                and h.heading == hit.heading
                for h in hits
            )
            if not overlaps:
                hits.append(hit)
            if len(hits) >= k:
                break
        return hits
