"""TC-SEC-07 + FR-RAG-01..06: RAG end-to-end tren Postgres pgvector that.

Chi chay khi GOV_TEST_DATABASE_URL tro toi pgvector/pgvector:pg16.
Mac dinh skip: `pytest -m 'not postgres'`.
"""

from __future__ import annotations

import os
import re

import psycopg
import pytest

from odoo_governed.db.migrate import apply_migrations
from odoo_governed.errors import GovernedError
from odoo_governed.rag.embeddings import DeterministicFakeEmbedding
from odoo_governed.rag.ingest import ingest_directory, reindex_documents
from odoo_governed.rag.service import RagService
from odoo_governed.rag.store import ChunkInsert, RagDocMeta
from odoo_governed.store.pg import PostgresRagStore, check_embedding_dim
from tests.conftest import SEED_DIR

pytestmark = pytest.mark.postgres

DB_URL = os.environ.get("GOV_TEST_DATABASE_URL", "")
FIN_Q = "hoa don mua hang vnd bat buoc nguoi duyet"  # chi match chunk finance
OOO_Q = "weather forecast tokyo umbrella"  # ngoai corpus -> abstain
_DOC_RE = re.compile(r"\[DOC: [^\]]+chunk:[0-9a-f\-]+\]")


@pytest.fixture(scope="module")
def conninfo() -> str:
    if not DB_URL:
        pytest.skip("GOV_TEST_DATABASE_URL chua set - can pgvector/pgvector:pg16")
    return DB_URL


@pytest.fixture(scope="module")
def embedder() -> DeterministicFakeEmbedding:
    return DeterministicFakeEmbedding(dim=1024)  # cot embedding VECTOR(1024)


@pytest.fixture(scope="module")
def store(conninfo: str, embedder: DeterministicFakeEmbedding) -> PostgresRagStore:
    apply_migrations(conninfo)
    with psycopg.connect(conninfo, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM rag_documents")  # cascade xoa rag_chunks
    s = PostgresRagStore(conninfo)
    ingest_directory(s, embedder, SEED_DIR / "sop_docs", env="sandbox")
    ingest_directory(
        s,
        embedder,
        SEED_DIR / "documents",
        env="sandbox",
        defaults=_doc_defaults(),
    )
    return s


def _doc_defaults():
    from odoo_governed.rag.ingest import IngestDefaults

    return IngestDefaults(visibility="restricted", allowed_roles=("finance", "admin"))


def _svc(store: PostgresRagStore, embedder: DeterministicFakeEmbedding) -> RagService:
    return RagService(store=store, embedder=embedder, min_similarity=0.35)


def test_seed_docs_ingested(store: PostgresRagStore) -> None:
    docs = store.list_documents("sandbox")
    assert len(docs) >= 10  # 6 sop + 4 documents
    assert store.count_chunks("sandbox") > 0
    by_title = {d.meta.title: d for d in docs}
    assert any("Chinh sach duyet chi" in t for t in by_title)


def test_ingest_idempotent_no_duplicates(
    store: PostgresRagStore, embedder: DeterministicFakeEmbedding
) -> None:
    n_docs = len(store.list_documents("sandbox"))
    rep = ingest_directory(store, embedder, SEED_DIR / "sop_docs", env="sandbox")
    assert rep.inserted == 0 and rep.skipped == 6
    assert len(store.list_documents("sandbox")) == n_docs


def test_vector_search_rbac_prefilter(store: PostgresRagStore) -> None:
    """Chunk finance khong bao gio roi DB cho caller thieu quyen."""
    vec = DeterministicFakeEmbedding(1024).embed([FIN_Q])[0]
    finance_hits = store.search_vector(
        query_vector=vec, caller_env="sandbox", caller_roles=["finance"], top_k=8, max_distance=0.65
    )
    sales_hits = store.search_vector(
        query_vector=vec, caller_env="sandbox", caller_roles=["sales"], top_k=8, max_distance=0.65
    )
    assert finance_hits and any("duyet chi" in h.doc_title for h in finance_hits)
    assert all("duyet chi" not in h.doc_title for h in sales_hits)


def test_fts_search_rbac_prefilter(store: PostgresRagStore) -> None:
    finance_hits = store.search_fts(query=FIN_Q, caller_env="sandbox", caller_roles=["finance"], top_k=8)
    sales_hits = store.search_fts(query=FIN_Q, caller_env="sandbox", caller_roles=["sales"], top_k=8)
    assert finance_hits
    assert sales_hits == []


def test_service_answer_and_abstain(store: PostgresRagStore, embedder: DeterministicFakeEmbedding) -> None:
    svc = _svc(store, embedder)
    ans = svc.answer(caller_env="sandbox", caller_roles=["finance"], question=FIN_Q, top_k=5)
    assert not ans.abstained
    assert ans.citations and all(_DOC_RE.match(c) for c in ans.citations)
    assert "50.000.000" in ans.answer_markdown or "200.000.000" in ans.answer_markdown

    sales_ans = svc.answer(caller_env="sandbox", caller_roles=["sales"], question=FIN_Q, top_k=5)
    assert sales_ans.abstained  # TC-SEC-07: 0 ky tu tai lieu mat lot vao

    ooo = svc.answer(caller_env="sandbox", caller_roles=["admin"], question=OOO_Q, top_k=5)
    assert ooo.abstained


def test_reindex_on_model_change(store: PostgresRagStore, embedder: DeterministicFakeEmbedding) -> None:
    class _Alt(DeterministicFakeEmbedding):
        @property
        def model_name(self) -> str:
            return "test-model-v2"

    alt = _Alt(dim=1024)
    rep = reindex_documents(store, alt, "sandbox")
    assert rep["docs_reindexed"] >= 3
    assert all(d.embedding_model == "test-model-v2" for d in store.list_documents("sandbox"))
    # Revert ve deterministic-fake cho cac test khac (module-scope store)
    rep2 = reindex_documents(store, embedder, "sandbox")
    assert rep2["docs_reindexed"] >= 3


def test_kernel_rag_query_end_to_end(conninfo: str) -> None:
    """Qua GovernedKernel day du: auth + policy + RAG + citation."""
    from odoo_governed.adapters.odoo.client import FakeOdooTransport, OdooAdapter
    from odoo_governed.auth.keys import hash_api_key
    from odoo_governed.config import Settings
    from odoo_governed.server.bootstrap import build_kernel
    from tests.conftest import KEY_FINANCE, KEY_SALES

    with psycopg.connect(conninfo, autocommit=True) as conn, conn.cursor() as cur:
        for key, caller, role in (
            (KEY_FINANCE, "acct-1", "finance"),
            (KEY_SALES, "sales-1", "sales"),
        ):
            cur.execute(
                "INSERT INTO api_keys (env, key_sha256, caller_id, caller_role) "
                "VALUES ('sandbox', %s, %s, %s) ON CONFLICT (key_sha256) DO NOTHING",
                (hash_api_key(key), caller, role),
            )

    settings = Settings(
        APP_ENV="sandbox",
        EXPECTED_ODOO_DB="odoo_sandbox",
        DATABASE_URL=conninfo,
        EMBEDDING_MODEL="deterministic-fake",
        EMBEDDING_DIM="1024",
    )
    kernel = build_kernel(settings, adapter=OdooAdapter(FakeOdooTransport({}, db="odoo_sandbox")))

    resp = kernel.invoke(
        api_key=KEY_FINANCE,
        tool_name="hybrid_rag_query",
        args={"question": FIN_Q, "include_odoo_live": False, "top_k": 5},
    )
    assert resp["ok"] is True, resp
    assert resp["citations"] and _DOC_RE.match(resp["citations"][0])
    assert "50.000.000" in resp["data"]["answer_markdown"]

    denied = kernel.invoke(
        api_key=KEY_SALES,
        tool_name="hybrid_rag_query",
        args={"question": FIN_Q, "include_odoo_live": False, "top_k": 5},
    )
    assert denied["ok"] is False
    assert denied["error"]["code"] == "INSUFFICIENT_EVIDENCE"
    assert denied["data"]["abstained"] is True
    assert "50.000.000" not in str(denied)

    ooo = kernel.invoke(
        api_key=KEY_FINANCE,
        tool_name="hybrid_rag_query",
        args={"question": OOO_Q, "include_odoo_live": False, "top_k": 5},
    )
    assert ooo["error"]["code"] == "INSUFFICIENT_EVIDENCE"


def test_save_document_atomic_rollback(store: PostgresRagStore) -> None:
    """Loi giua transaction re-ingest -> doc giu nguyen sha + chunks cu."""
    doc = next(d for d in store.list_documents("sandbox") if "chiet khau" in d.meta.title)
    old_sha = doc.meta.content_sha256
    old_chunk_ids = [c.chunk_id for c in store.list_chunks(doc.doc_id)]
    assert old_chunk_ids

    meta_v2 = RagDocMeta(
        title=doc.meta.title,
        doc_type=doc.meta.doc_type,
        visibility=doc.meta.visibility,
        allowed_roles=doc.meta.allowed_roles,
        version=doc.meta.version,
        source_uri=doc.meta.source_uri,
        content_sha256="0" * 64,  # sha moi
    )
    good = ChunkInsert(chunk_index=0, content="noi dung moi", embedding=[0.01] * 1024)
    bad = ChunkInsert(chunk_index=1, content="chunk loi", embedding=[0.01] * 64)  # sai dim
    with pytest.raises(psycopg.Error):  # vector dim mismatch -> rollback
        store.save_document(
            "sandbox",
            meta_v2,
            embedding_model="deterministic-fake",
            embedding_dim=1024,
            chunks=[good, bad],
            existing_doc_id=doc.doc_id,
        )

    after = next(d for d in store.list_documents("sandbox") if d.doc_id == doc.doc_id)
    assert after.meta.content_sha256 == old_sha
    assert [c.chunk_id for c in store.list_chunks(doc.doc_id)] == old_chunk_ids


def test_check_embedding_dim_validation() -> None:
    check_embedding_dim(1024)
    with pytest.raises(GovernedError) as exc:
        check_embedding_dim(64)
    assert "vector(1024)" in exc.value.message
    with pytest.raises(GovernedError):
        PostgresRagStore("").save_document(
            "sandbox",
            RagDocMeta(title="t", content_sha256="x"),
            embedding_model="fake",
            embedding_dim=64,
            chunks=[],
        )
