"""RagStore interface + InMemoryRagStore cho test (rag_documents/rag_chunks).

PostgresRagStore (store/pg.py) implement cung protocol nay tren pgvector that.
InMemoryRagStore giu nguyen semantics: RBAC pre-filter, UNIQUE
(env, content_sha256, version), cosine distance cutoff, FTS token-overlap.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Protocol

from odoo_governed.rag.embeddings import cosine_similarity
from odoo_governed.rag.retrieval import RetrievedChunk

DOC_TYPES: frozenset[str] = frozenset({"sop", "policy", "contract", "catalog", "invoice_archive"})
VISIBILITIES: frozenset[str] = frozenset({"public", "restricted"})

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


def _tokenize(text: str) -> list[str]:
    """Tach token theo word-chars (bo dau cau) - xap xi tsvector 'simple'."""
    return _TOKEN_RE.findall(text.lower())


@dataclass(frozen=True)
class RagDocMeta:
    """Metadata nhan quyen + nguon cua mot tai lieu RAG (FR-RAG-01)."""

    title: str
    doc_type: str = "sop"
    visibility: str = "public"
    allowed_roles: tuple[str, ...] = ()
    version: str = "1.0"
    source_uri: str = ""
    content_sha256: str = ""
    effective_date: str | None = None


@dataclass
class RagDocRecord:
    """Mot dong rag_documents."""

    doc_id: str
    env: str
    meta: RagDocMeta
    embedding_model: str
    embedding_dim: int
    is_active: bool = True


@dataclass(frozen=True)
class ChunkRow:
    """Cap (chunk_id, content) dung cho reindex."""

    chunk_id: str
    content: str


class RagStore(Protocol):
    """Store cho rag_documents + rag_chunks (PG hoac in-memory)."""

    # ---------- documents ----------

    def find_document(self, env: str, content_sha256: str, version: str) -> RagDocRecord | None:
        """Tra ve doc theo khoa idempotent (env, content_sha256, version)."""
        ...

    def find_document_by_source(self, env: str, source_uri: str) -> RagDocRecord | None:
        """Tra ve doc moi nhat theo source_uri (de update khi file doi noi dung)."""
        ...

    def insert_document(self, env: str, meta: RagDocMeta, *, embedding_model: str, embedding_dim: int) -> str:
        """Insert doc moi; tra ve doc_id."""
        ...

    def update_document(self, doc_id: str, meta: RagDocMeta) -> None:
        """Cap nhat metadata + hash khi file nguon doi noi dung."""
        ...

    def update_embedding_meta(self, doc_id: str, model: str, dim: int) -> None:
        """Ghi nhan model/dim embedding moi sau reindex."""
        ...

    def list_documents(self, env: str) -> list[RagDocRecord]: ...

    def count_chunks(self, env: str) -> int: ...

    # ---------- chunks ----------

    def delete_chunks(self, doc_id: str) -> int: ...

    def insert_chunk(
        self,
        doc_id: str,
        env: str,
        *,
        chunk_index: int,
        section_title: str | None,
        page_number: int | None,
        content: str,
        embedding: list[float],
        metadata: dict[str, Any] | None = None,
    ) -> str:
        """Insert 1 chunk; tra ve chunk_id."""
        ...

    def list_chunks(self, doc_id: str) -> list[ChunkRow]: ...

    def update_chunk_embedding(self, chunk_id: str, embedding: list[float]) -> None: ...

    # ---------- retrieval (RBAC pre-filter o TANG STORE) ----------

    def search_vector(
        self,
        *,
        query_vector: list[float],
        caller_env: str,
        caller_roles: list[str],
        top_k: int,
        max_distance: float,
        doc_types: list[str] | None = None,
    ) -> list[RetrievedChunk]: ...

    def search_fts(
        self,
        *,
        query: str,
        caller_env: str,
        caller_roles: list[str],
        top_k: int,
        doc_types: list[str] | None = None,
    ) -> list[RetrievedChunk]: ...


@dataclass
class _MemChunk:
    chunk_id: str
    doc_id: str
    env: str
    chunk_index: int
    section_title: str | None
    page_number: int | None
    content: str
    embedding: list[float]
    metadata: dict[str, Any]


class InMemoryRagStore:
    """RagStore in-memory cho unit test - giu dung semantics RBAC/dedupe."""

    def __init__(self) -> None:
        self._docs: dict[str, RagDocRecord] = {}
        self._chunks: dict[str, _MemChunk] = {}

    # ---------- helpers ----------

    def _visible(self, doc: RagDocRecord, caller_env: str, caller_roles: list[str]) -> bool:
        """Cung dieu kien _RBAC_WHERE o tang SQL."""
        if doc.env != caller_env or not doc.is_active:
            return False
        return doc.meta.visibility == "public" or bool(set(doc.meta.allowed_roles) & set(caller_roles))

    def _doc_rows(
        self, caller_env: str, caller_roles: list[str], doc_types: list[str] | None
    ) -> Iterator[tuple[RagDocRecord, _MemChunk]]:
        for c in self._chunks.values():
            doc = self._docs[c.doc_id]
            if doc_types and doc.meta.doc_type not in doc_types:
                continue
            if self._visible(doc, caller_env, caller_roles):
                yield doc, c

    # ---------- documents ----------

    def find_document(self, env: str, content_sha256: str, version: str) -> RagDocRecord | None:
        for d in self._docs.values():
            if d.env == env and d.meta.content_sha256 == content_sha256 and d.meta.version == version:
                return d
        return None

    def find_document_by_source(self, env: str, source_uri: str) -> RagDocRecord | None:
        for d in self._docs.values():
            if d.env == env and d.meta.source_uri == source_uri:
                return d
        return None

    def insert_document(self, env: str, meta: RagDocMeta, *, embedding_model: str, embedding_dim: int) -> str:
        if self.find_document(env, meta.content_sha256, meta.version) is not None:
            raise ValueError(f"Trung (env, content_sha256, version): {meta.title}")
        doc_id = str(uuid.uuid4())
        self._docs[doc_id] = RagDocRecord(
            doc_id=doc_id,
            env=env,
            meta=meta,
            embedding_model=embedding_model,
            embedding_dim=embedding_dim,
        )
        return doc_id

    def update_document(self, doc_id: str, meta: RagDocMeta) -> None:
        self._docs[doc_id].meta = meta

    def update_embedding_meta(self, doc_id: str, model: str, dim: int) -> None:
        self._docs[doc_id].embedding_model = model
        self._docs[doc_id].embedding_dim = dim

    def list_documents(self, env: str) -> list[RagDocRecord]:
        return [d for d in self._docs.values() if d.env == env]

    def count_chunks(self, env: str) -> int:
        return sum(1 for c in self._chunks.values() if c.env == env)

    # ---------- chunks ----------

    def delete_chunks(self, doc_id: str) -> int:
        ids = [cid for cid, c in self._chunks.items() if c.doc_id == doc_id]
        for cid in ids:
            del self._chunks[cid]
        return len(ids)

    def insert_chunk(
        self,
        doc_id: str,
        env: str,
        *,
        chunk_index: int,
        section_title: str | None,
        page_number: int | None,
        content: str,
        embedding: list[float],
        metadata: dict[str, Any] | None = None,
    ) -> str:
        chunk_id = str(uuid.uuid4())
        self._chunks[chunk_id] = _MemChunk(
            chunk_id=chunk_id,
            doc_id=doc_id,
            env=env,
            chunk_index=chunk_index,
            section_title=section_title,
            page_number=page_number,
            content=content,
            embedding=list(embedding),
            metadata=dict(metadata or {}),
        )
        return chunk_id

    def list_chunks(self, doc_id: str) -> list[ChunkRow]:
        rows = [c for c in self._chunks.values() if c.doc_id == doc_id]
        rows.sort(key=lambda c: c.chunk_index)
        return [ChunkRow(chunk_id=c.chunk_id, content=c.content) for c in rows]

    def update_chunk_embedding(self, chunk_id: str, embedding: list[float]) -> None:
        self._chunks[chunk_id].embedding = list(embedding)

    # ---------- retrieval ----------

    def search_vector(
        self,
        *,
        query_vector: list[float],
        caller_env: str,
        caller_roles: list[str],
        top_k: int,
        max_distance: float,
        doc_types: list[str] | None = None,
    ) -> list[RetrievedChunk]:
        scored: list[tuple[float, RagDocRecord, _MemChunk]] = []
        for doc, c in self._doc_rows(caller_env, caller_roles, doc_types):
            sim = cosine_similarity(query_vector, c.embedding)
            if 1.0 - sim <= max_distance:
                scored.append((sim, doc, c))
        scored.sort(key=lambda t: t[0], reverse=True)
        return [self._to_chunk(doc, c, sim, similarity=sim) for sim, doc, c in scored[:top_k]]

    def search_fts(
        self,
        *,
        query: str,
        caller_env: str,
        caller_roles: list[str],
        top_k: int,
        doc_types: list[str] | None = None,
    ) -> list[RetrievedChunk]:
        q_tokens = {t for t in _tokenize(query) if len(t) > 1}
        if not q_tokens:
            return []
        scored: list[tuple[float, RagDocRecord, _MemChunk]] = []
        needle = query.lower().strip()
        for doc, c in self._doc_rows(caller_env, caller_roles, doc_types):
            content = c.content.lower()
            c_tokens = set(_tokenize(c.content))
            # Xap xi plainto_tsquery('simple'): AND moi token + ILIKE substring
            if q_tokens <= c_tokens or needle in content:
                scored.append((1.0, doc, c))
        scored.sort(key=lambda t: t[1].doc_id)
        return [self._to_chunk(doc, c, s) for s, doc, c in scored[:top_k]]

    def _to_chunk(
        self, doc: RagDocRecord, c: _MemChunk, score: float, *, similarity: float = 0.0
    ) -> RetrievedChunk:
        return RetrievedChunk.from_row(
            {
                "chunk_id": c.chunk_id,
                "doc_id": doc.doc_id,
                "content": c.content,
                "section_title": c.section_title,
                "page_number": c.page_number,
                "title": doc.meta.title,
                "version": doc.meta.version,
                "doc_type": doc.meta.doc_type,
            },
            score,
            similarity=similarity,
        )
