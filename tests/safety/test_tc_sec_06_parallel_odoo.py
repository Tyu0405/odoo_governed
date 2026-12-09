"""TC-SEC-06 (tang Odoo + Postgres that): 2 request song song cung
idempotency_key -> dung 1 ban nhap tren Odoo.

Khac test in-memory: day la claim nguyen tu qua PostgresJobStore
(UNIQUE env+idempotency_key) + tao record that tren sandbox - giong
hinh thai production (job store chia se giua nhieu process).

Can: GOV_TEST_DATABASE_URL + GOV_TEST_ODOO_URL/KEY (+ DB container de verify).
"""

from __future__ import annotations

import threading
import uuid

import psycopg
import pytest

from odoo_governed.adapters.odoo.client import OdooAdapter
from odoo_governed.adapters.odoo.transport import Json2Transport
from odoo_governed.auth.keys import hash_api_key
from odoo_governed.config import Settings
from odoo_governed.db.migrate import apply_migrations
from odoo_governed.server.bootstrap import build_kernel
from tests.safety.conftest import ODOO_DB, ODOO_KEY, ODOO_URL, PG_URL

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.odoo,
    pytest.mark.skipif(not PG_URL, reason="chua co GOV_TEST_DATABASE_URL"),
    pytest.mark.skipif(not (ODOO_URL and ODOO_KEY), reason="chua co GOV_TEST_ODOO_URL/KEY"),
]

KEY = "ogk_sec06_parallel_key"


@pytest.fixture(scope="module")
def pg_kernel():
    apply_migrations(PG_URL)
    with psycopg.connect(PG_URL, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO api_keys (env, key_sha256, caller_id, caller_role) "
            "VALUES ('sandbox', %s, 'sec06-tester', 'admin') "
            "ON CONFLICT (key_sha256) DO NOTHING",
            (hash_api_key(KEY),),
        )
    settings = Settings(
        APP_ENV="sandbox",
        EXPECTED_ODOO_DB=ODOO_DB,
        DATABASE_URL=PG_URL,
        ODOO_BASE_URL=ODOO_URL,
        ODOO_SERVICE_API_KEY=ODOO_KEY,
        ADMIN_API_KEY=KEY,
    )
    adapter = OdooAdapter(Json2Transport(ODOO_URL, ODOO_DB, ODOO_KEY))
    return build_kernel(settings, adapter=adapter), adapter


def test_parallel_same_key_creates_single_bill(pg_kernel) -> None:
    kernel, adapter = pg_kernel
    partners = adapter.search_partners("NCC", partner_type="supplier", limit=1)
    assert partners
    ref = f"SEC06-PAR-{uuid.uuid4().hex[:10]}"
    idem = f"sec06-par-{uuid.uuid4().hex[:8]}"
    args = {
        "idempotency_key": idem,
        "partner_id": int(partners[0]["id"]),
        "invoice_ref": ref,
        "invoice_date": "2026-12-01",
        "currency": "VND",
        "lines": [{"description": "t", "quantity": 1, "unit_price": 100}],
    }

    barrier = threading.Barrier(3)
    results: list[dict] = [None, None]  # type: ignore[list-item]

    def worker(i: int) -> None:
        barrier.wait()
        results[i] = kernel.invoke(api_key=KEY, tool_name="create_draft_vendor_bill", args=args)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    barrier.wait()
    for t in threads:
        t.join(timeout=60)

    assert all(r and r["ok"] for r in results), results
    move_ids = {r["data"].get("draft_move_id") or r["data"].get("odoo_record_id") for r in results}
    assert len(move_ids) == 1, f"2 request tao 2 draft: {move_ids}"

    bills = adapter.get_vendor_bills([["ref", "=", ref], ["move_type", "=", "in_invoice"]])
    assert len(bills) == 1, f"tren Odoo co {len(bills)} bill ref={ref}"

    # ingestion_jobs cung chi co 1 job cho key nay.
    with psycopg.connect(PG_URL) as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM ingestion_jobs WHERE idempotency_key=%s", (idem,))
        (n,) = cur.fetchone()
    assert n == 1
