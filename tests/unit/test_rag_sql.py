"""Unit test: cau SQL RAG giu dung RBAC pre-filter cung (FR-RAG-03)."""

from __future__ import annotations

from odoo_governed.rag.retrieval import FTS_SQL, VECTOR_SQL


def test_rbac_prefilter_sql_shape() -> None:
    for sql in (VECTOR_SQL, FTS_SQL):
        assert "d.env = %(caller_env)s" in sql
        assert "d.is_active = TRUE" in sql
        assert "d.allowed_roles && %(caller_roles)s" in sql
        assert "visibility = 'public'" in sql


def test_deterministic_fake_embedding() -> None:
    from odoo_governed.rag.embeddings import DeterministicFakeEmbedding, cosine_similarity

    emb = DeterministicFakeEmbedding(dim=32)
    v1 = emb.embed(["chinh sach chiet khau ban hang"])[0]
    v2 = emb.embed(["chinh sach chiet khau ban hang"])[0]
    emb.embed(["hoa don dien tu khac biet hoan toan"])[0]
    assert v1 == v2  # deterministic
    assert len(v1) == 32
    assert cosine_similarity(v1, v2) > 0.99
