"""RagService: retrieve (vector+FTS+RRF) -> answer co trich dan hoac abstain.

Pipeline (FR-RAG-02/03/05/06):
1. Embed cau hoi -> search_vector (cosine, co cat theo max_distance).
2. search_fts (tsvector/keyword).
3. RRF k=60 -> top_k chunk, da qua RBAC pre-filter o tang SQL.
4. Khong co bang chung -> abstain (fail-closed, FR-RAG-06).
5. Tong hop dang trich xuat (extractive digest - chua co LLM local):
   liet ke cac doan lieu quan nhat kem citation; CitationVerifier kiem lai
   moi citation ton tai that trong context, sai -> abstain.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from odoo_governed.rag.citations import ABSTAIN_MESSAGE, CitationVerifier, RagAnswer
from odoo_governed.rag.embeddings import EmbeddingProvider
from odoo_governed.rag.retrieval import (
    RagContext,
    RetrievedChunk,
    reciprocal_rank_fusion,
)
from odoo_governed.rag.store import RagStore

_WS_RE = re.compile(r"\s+")


@dataclass
class RagService:
    """Goi mot diem cho hybrid_rag_query handler."""

    store: RagStore
    embedder: EmbeddingProvider
    min_similarity: float = 0.35
    verifier: CitationVerifier = field(default_factory=CitationVerifier)
    max_answer_chunks: int = 3
    max_odoo_records: int = 5
    excerpt_chars: int = 400

    def retrieve(
        self,
        *,
        caller_env: str,
        caller_roles: list[str],
        question: str,
        top_k: int,
        doc_types: list[str] | None = None,
    ) -> RagContext:
        """Truy xuat hybrid; chunk vuot quyen khong bao gio roi store."""
        query_vec = self.embedder.embed([question])[0]
        vector_hits = self.store.search_vector(
            query_vector=query_vec,
            caller_env=caller_env,
            caller_roles=caller_roles,
            top_k=top_k,
            max_distance=1.0 - self.min_similarity,
            doc_types=doc_types,
        )
        fts_hits = self.store.search_fts(
            query=question,
            caller_env=caller_env,
            caller_roles=caller_roles,
            top_k=top_k,
            doc_types=doc_types,
        )
        fused = reciprocal_rank_fusion([vector_hits, fts_hits])[:top_k]
        return RagContext(chunks=fused)

    def answer(
        self,
        *,
        caller_env: str,
        caller_roles: list[str],
        question: str,
        top_k: int,
        doc_types: list[str] | None = None,
        odoo_records: list[dict[str, Any]] | None = None,
    ) -> RagAnswer:
        """Tra RagAnswer co citations, hoac abstain khi thieu nguon.

        `odoo_records`: ban ghi Odoo live da qua RBAC/redact o tang handler
        (FR-RAG-04); moi record can {model, id, summary, citation}.
        """
        ctx = self.retrieve(
            caller_env=caller_env,
            caller_roles=caller_roles,
            question=question,
            top_k=top_k,
            doc_types=doc_types,
        )
        if odoo_records:
            ctx.odoo_records.extend(odoo_records)
        if not ctx.is_sufficient():
            return RagAnswer(ABSTAIN_MESSAGE, abstained=True)

        answer = self._synthesize(ctx.chunks, ctx.odoo_records)
        check = self.verifier.verify(
            answer,
            valid_chunk_ids={c.chunk_id for c in ctx.chunks},
            valid_odoo_records={(str(r["model"]), int(r["id"])) for r in ctx.odoo_records},
        )
        if not check.ok:
            # Citation gia -> fail-closed, khong bao gio tra citation bia.
            return RagAnswer(ABSTAIN_MESSAGE, abstained=True)

        doc_cites = [c.citation for c in ctx.chunks[: self.max_answer_chunks]]
        odoo_cites = [str(r["citation"]) for r in ctx.odoo_records[: self.max_odoo_records]]
        confidence = ctx.top_similarity if ctx.top_similarity > 0 else self.min_similarity
        return RagAnswer(
            answer_markdown=answer,
            citations=doc_cites + odoo_cites,
            confidence=round(min(confidence, 1.0), 4),
            abstained=False,
        )

    def _synthesize(self, chunks: list[RetrievedChunk], odoo_records: list[dict[str, Any]]) -> str:
        """Digest trich xuat: moi bullet = trich doan/so lieu + citation verifiable."""
        parts: list[str] = []
        if chunks:
            bullets = []
            for c in chunks[: self.max_answer_chunks]:
                excerpt = _WS_RE.sub(" ", c.content).strip()[: self.excerpt_chars]
                bullets.append(f"- {excerpt} {c.citation}")
            parts.append(
                "Cac doan tai lieu lien quan nhat trong pham vi quyen truy cap:\n\n" + "\n".join(bullets)
            )
        if odoo_records:
            lines = [f"- {r['summary']} {r['citation']}" for r in odoo_records[: self.max_odoo_records]]
            parts.append("Du lieu Odoo truc tiep (da qua kiem tra quyen caller):\n\n" + "\n".join(lines))
        return "\n\n".join(parts)
