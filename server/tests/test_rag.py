import hashlib

from qdrant_client import AsyncQdrantClient

from mad_api.rag import KnowledgeBase, sparse_vector


async def fake_embed(texts: list[str], kind: str) -> list[list[float]]:
    out = []
    for t in texts:
        v = [0.0] * 16
        for word in t.lower().split():
            v[int(hashlib.md5(word.encode()).hexdigest(), 16) % 16] += 1.0  # noqa: S324 - test only
        out.append(v)
    return out


DOCS = {
    "aprobaciones.md": "# Aprobaciones\nMADI aprueba permisos con Permitir, Denegar o Siempre.\nSi nadie responde, no decide.\n",
    "personaje.md": "# Personaje\nLa esfera de puntos cambia de color según el ánimo.\n",
    "hook.rs": "fn approve_permission() { /* allow or deny */ }\n",
}


def test_sparse_vectors_are_unique_and_query_flat():
    v = sparse_vector("permiso permiso aprobación")
    assert len(set(v.indices)) == len(v.indices)
    q = sparse_vector("permiso permiso", query=True)
    assert q.values == [1.0]


async def test_hybrid_search_is_isolated_per_department():
    client = AsyncQdrantClient(location=":memory:")
    kb = KnowledgeBase(client, "mad_chunks", embed=fake_embed, dims=16)
    for name, text in DOCS.items():
        assert await kb.ingest("ventas", name, name, text) >= 1
    await kb.ingest("rrhh", "secreto.md", "secreto.md", "# Nóminas\nPermisos de vacaciones del personal.\n")

    hits = await kb.search("ventas", "aprobar permisos", k=2)
    assert hits[0].source == "aprobaciones.md"
    assert all(h.source != "secreto.md" for h in await kb.search("ventas", "vacaciones nóminas permisos", k=10))
    assert (await kb.search("rrhh", "vacaciones", k=3))[0].source == "secreto.md"
    assert await kb.count("ventas") == 3

    # Re-ingesting replaces the document's chunks; deleting removes them.
    await kb.ingest("ventas", "personaje.md", "personaje.md", "# Personaje\nAhora es un cubo.\n")
    assert await kb.count("ventas") == 3
    await kb.delete_document("ventas", "personaje.md")
    assert await kb.count("ventas") == 2
    assert (await kb.search("ventas", "approve permission", k=1))[0].source == "hook.rs"


async def test_lexical_only_without_embeddings():
    kb = KnowledgeBase(AsyncQdrantClient(location=":memory:"), "c")
    await kb.ingest("d", "a.md", "a.md", "# Guía\nCómo instalar el servidor MAD con Docker.\n")
    hits = await kb.search("d", "instalar docker", k=3)
    assert hits and not hits[0].semantic
    assert await kb.search("d", "   ") == []
    assert await KnowledgeBase(AsyncQdrantClient(location=":memory:"), "empty").search("d", "x") == []
