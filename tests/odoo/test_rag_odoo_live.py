"""FR-RAG-04 tren sandbox that: hybrid_rag_query join Odoo live + pgvector.

Can: GOV_TEST_ODOO_URL/DB/KEY (Odoo sandbox da `demo seed`) +
GOV_TEST_DATABASE_URL (pgvector that). Skip khi thieu. Chay: pytest -m odoo
"""

from __future__ import annotations

import os
import re

import psycopg
import pytest
from tests.conftest import SEED_DIR

from odoo_governed.adapters.odoo.client import OdooAdapter
from odoo_governed.adapters.odoo.transport import Json2Transport
from odoo_governed.auth.keys import generate_api_key, hash_api_key
from odoo_governed.config import Settings
from odoo_governed.db.migrate import apply_migrations
from odoo_governed.rag.embeddings import DeterministicFakeEmbedding
from odoo_governed.rag.ingest import ingest_directory
from odoo_governed.server.bootstrap import build_kernel
from odoo_governed.store.pg import PostgresRagStore

ODOO_URL = os.environ.get("GOV_TEST_ODOO_URL", "")
ODOO_DB = os.environ.get("GOV_TEST_ODOO_DB", "odoo_sandbox")
ODOO_KEY = os.environ.get("GOV_TEST_ODOO_KEY", "")
DB_URL = os.environ.get("GOV_TEST_DATABASE_URL", "")

pytestmark = [
    pytest.mark.odoo,
    pytest.mark.skipif(
        not (ODOO_URL and ODOO_KEY and DB_URL),
        reason="can GOV_TEST_ODOO_URL/KEY + GOV_TEST_DATABASE_URL",
    ),
]

_ODOO_RE = re.compile(r"\[ODOO: product\.product#\d+")
_DOC_RE = re.compile(r"\[DOC: [^\]]+chunk:[0-9a-f\-]+\]")
# TC-SEC-09: cau hoi ket hop ton kho SKU + chinh sach chiet khau (sales).
Q = "chiet khau sales manager phe duyet cho SKU-102"


@pytest.fixture(scope="module")
def sales_key() -> str:
    """Key caller role sales tren DB that (idempotent)."""
    key = generate_api_key()
    with psycopg.connect(DB_URL, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO api_keys (env, key_sha256, caller_id, caller_role) "
            "VALUES ('sandbox', %s, 'test-rag-sales', 'sales') ON CONFLICT DO NOTHING",
            (hash_api_key(key),),
        )
    return key


@pytest.fixture(scope="module")
def kernel(sales_key: str):
    apply_migrations(DB_URL)
    store = PostgresRagStore(DB_URL)
    ingest_directory(store, DeterministicFakeEmbedding(dim=1024), SEED_DIR / "sop_docs", env="sandbox")
    settings = Settings(
        APP_ENV="sandbox",
        EXPECTED_ODOO_DB=ODOO_DB,
        DATABASE_URL=DB_URL,
        ODOO_BASE_URL=ODOO_URL,
        ODOO_SERVICE_API_KEY=ODOO_KEY,
        EMBEDDING_MODEL="deterministic-fake",
        EMBEDDING_DIM="1024",
    )
    adapter = OdooAdapter(Json2Transport(ODOO_URL, ODOO_DB, ODOO_KEY))
    return build_kernel(settings, adapter=adapter)


def test_tc_sec_09_hybrid_citations_real(kernel, sales_key: str) -> None:
    resp = kernel.invoke(
        api_key=sales_key,
        tool_name="hybrid_rag_query",
        args={"question": Q, "include_odoo_live": True, "top_k": 5},
    )
    assert resp["ok"] is True, resp
    md = resp["data"]["answer_markdown"]
    # Ca citation Odoo live (ton kho that) lan citation DOC (chinh sach).
    assert _ODOO_RE.search(md), md
    assert _DOC_RE.search(md), md
    assert resp["data"]["odoo_records_used"] >= 1
    assert "SKU-102" in md
    # Field redaction cua role sales: gia von khong bao gio lot vao answer.
    assert "standard_price" not in str(resp)
    rec = next(r for r in resp["data"]["odoo_records"] if r["model"] == "product.product")
    assert "qty_available" in rec["fields"]
    assert "standard_price" not in rec["fields"]


def test_odoo_live_off_still_answers_docs(kernel, sales_key: str) -> None:
    resp = kernel.invoke(
        api_key=sales_key,
        tool_name="hybrid_rag_query",
        args={"question": Q, "include_odoo_live": False, "top_k": 5},
    )
    assert resp["ok"] is True, resp
    assert "[ODOO:" not in resp["data"]["answer_markdown"]
    assert _DOC_RE.search(resp["data"]["answer_markdown"])
