"""Hybrid retrieval: vector (HNSW) + FTS + RRF k=60, RBAC pre-filter (FR-RAG-02/03).

RBAC Security Trimming bat buoc O TANG SQL - cau SQL duoi day giu nguyen
dieu kien loc cung theo FR-RAG-03; tuyet doi khong lay chunk vuot quyen
roi moi loc o tang prompt.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Dieu kien RBAC cung theo FR-RAG-03 - KHONG DUOC SUA/NUT khi reuse.
_RBAC_WHERE = (
    "d.env = %(caller_env)s AND d.is_active = TRUE "
    "AND (d.visibility = 'public' OR d.allowed_roles && %(caller_roles)s)"
)

# Loc theo doc_type khi caller truyen danh sach (NULL = khong loc)
_DOC_TYPE_WHERE = "(%(doc_types)s::text[] IS NULL OR d.doc_type = ANY(%(doc_types)s::text[]))"

# Vector cosine search tren HNSW index + nguong khoang cach (FR-RAG-06)
VECTOR_SQL = (
    "SELECT c.chunk_id, c.doc_id, c.content, c.section_title, c.page_number,\n"
    "       d.title, d.version, d.doc_type,\n"
    "       1 - (c.embedding <=> %(query_vec)s::vector) AS score\n"
    "FROM rag_chunks c\n"
    "JOIN rag_documents d ON d.doc_id = c.doc_id\n"
    f"WHERE {_RBAC_WHERE}\n"
    f"  AND {_DOC_TYPE_WHERE}\n"
    "  AND (c.embedding <=> %(query_vec)s::vector) <= %(max_distance)s\n"
    "ORDER BY c.embedding <=> %(query_vec)s::vector\n"
    "LIMIT %(top_k)s"
)

# Full-text search (ts_rank_cd) + pg_trgm cho ma SKU/so hop dong
FTS_SQL = (
    "SELECT c.chunk_id, c.doc_id, c.content, c.section_title, c.page_number,\n"
    "       d.title, d.version, d.doc_type,\n"
    "       ts_rank_cd(c.content_tsv, plainto_tsquery('simple', %(query)s)) AS score\n"
    "FROM rag_chunks c\n"
    "JOIN rag_documents d ON d.doc_id = c.doc_id\n"
    f"WHERE {_RBAC_WHERE}\n"
    f"  AND {_DOC_TYPE_WHERE}\n"
    "  AND (c.content_tsv @@ plainto_tsquery('simple', %(query)s)\n"
    "       OR c.content ILIKE '%%' || %(query)s || '%%')\n"
    "ORDER BY score DESC\n"
    "LIMIT %(top_k)s"
)

RRF_K = 60


@dataclass(frozen=True)
class RetrievedChunk:
    """Mot chunk duoc truy xuat kem nguon citation."""

    chunk_id: str
    doc_id: str
    content: str
    score: float
    section_title: str | None = None
    page_number: int | None = None
    doc_title: str = ""
    doc_version: str = ""
    doc_type: str = ""
    citation: str = ""
    similarity: float = 0.0

    @classmethod
    def from_row(cls, row: dict[str, Any], score: float, *, similarity: float = 0.0) -> RetrievedChunk:
        cid = str(row["chunk_id"])
        cite = (
            f"[DOC: {row.get('title', '')} | v{row.get('version', '')} | "
            f"p.{row.get('page_number') or '-'}/{row.get('section_title') or '-'} | chunk:{cid}]"
        )
        return cls(
            chunk_id=cid,
            doc_id=str(row["doc_id"]),
            content=str(row["content"]),
            score=score,
            section_title=row.get("section_title"),
            page_number=row.get("page_number"),
            doc_title=str(row.get("title", "")),
            doc_version=str(row.get("version", "")),
            doc_type=str(row.get("doc_type", "")),
            citation=cite,
            similarity=similarity,
        )


def reciprocal_rank_fusion(rankings: list[list[RetrievedChunk]], *, k: int = RRF_K) -> list[RetrievedChunk]:
    """Hop nhat top-K bang Reciprocal Rank Fusion (FR-RAG-02, k=60)."""
    scores: dict[str, float] = {}
    by_id: dict[str, RetrievedChunk] = {}
    for ranking in rankings:
        for rank, chunk in enumerate(ranking):
            scores[chunk.chunk_id] = scores.get(chunk.chunk_id, 0.0) + 1.0 / (k + rank + 1)
            if chunk.chunk_id not in by_id or chunk.similarity > by_id[chunk.chunk_id].similarity:
                by_id[chunk.chunk_id] = chunk
    fused: list[tuple[str, float]] = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    return [RetrievedChunk(**{**vars(by_id[cid]), "score": s}) for cid, s in fused]


@dataclass
class RagContext:
    """Ngu canh truy xuat hop le sau RBAC pre-filter + RRF.

    Vector path da bi SQL cat theo `max_distance` (nguong RAG_MIN_SIMILARITY),
    nen ton tai bat ky chunk nao = co bang chung du manh (vector hoac FTS).
    """

    chunks: list[RetrievedChunk] = field(default_factory=list)
    odoo_records: list[dict[str, Any]] = field(default_factory=list)

    @property
    def top_score(self) -> float:
        return max((c.score for c in self.chunks), default=0.0)

    @property
    def top_similarity(self) -> float:
        return max((c.similarity for c in self.chunks), default=0.0)

    def is_sufficient(self) -> bool:
        return bool(self.chunks or self.odoo_records)
