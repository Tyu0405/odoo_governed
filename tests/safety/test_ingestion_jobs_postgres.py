"""FR-DOC-01..06 e2e tren Postgres that: file -> FakeExtractor -> math check
-> idempotency -> draft qua kernel + FakeOdooTransport.

Chi chay khi GOV_TEST_DATABASE_URL tro toi Postgres co migrations.
"""

from __future__ import annotations

import base64
import os

import psycopg
import pytest

from odoo_governed.adapters.odoo.client import FakeOdooTransport, OdooAdapter
from odoo_governed.config import Settings
from odoo_governed.db.migrate import apply_migrations
from odoo_governed.extract.extractor import compute_idempotency_key
from odoo_governed.server.bootstrap import build_kernel
from odoo_governed.store.pg import PostgresJobStore
from tests.conftest import SEED_DIR

pytestmark = pytest.mark.postgres

DB_URL = os.environ.get("GOV_TEST_DATABASE_URL", "")
ADMIN_KEY = "ogk_test_pg_admin_99999"

_PARTNER = {
    "id": 101,
    "name": "NCC Demo Sao Mai",
    "vat": "SB-VN00000101",
    "email": "sales@demo-vendor1.example.com",
    "phone": "+84910000001",
    "is_company": True,
}


@pytest.fixture(scope="module")
def conninfo() -> str:
    if not DB_URL:
        pytest.skip("GOV_TEST_DATABASE_URL chua set - can Postgres + migrations")
    return DB_URL


@pytest.fixture
def pg_kernel(conninfo: str):
    apply_migrations(conninfo)
    with psycopg.connect(conninfo, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM ingestion_jobs")
    settings = Settings(
        APP_ENV="sandbox",
        EXPECTED_ODOO_DB="odoo_sandbox",
        DATABASE_URL=conninfo,
        ADMIN_API_KEY=ADMIN_KEY,
        EMBEDDING_MODEL="deterministic-fake",
    )
    transport = FakeOdooTransport({"res.partner": [_PARTNER]}, db="odoo_sandbox")
    kernel = build_kernel(settings, adapter=OdooAdapter(transport))
    return kernel, transport, PostgresJobStore(conninfo)


def test_invoice_end_to_end_draft_and_replay(pg_kernel) -> None:
    kernel, transport, job_store = pg_kernel
    file_bytes = (SEED_DIR / "documents" / "invoice_clean.json").read_bytes()
    key = compute_idempotency_key("sandbox", "vendor_bill", file_bytes)
    args = {
        "idempotency_key": key,
        "file_base64": base64.b64encode(file_bytes).decode(),
        "filename": "invoice_clean.json",
        "source_channel": "cli_ingest",
    }

    r1 = kernel.invoke(api_key=ADMIN_KEY, tool_name="extract_and_create_draft_vendor_bill", args=args)
    assert r1["ok"] is True, r1
    move_id = r1["data"]["draft_move_id"]
    assert move_id > 0

    job = job_store.get_by_idempotency_key("sandbox", key)
    assert job is not None
    assert job.status == "COMPLETED"
    assert job.odoo_model == "account.move" and job.odoo_record_id == move_id
    assert job.extracted_payload["invoice_ref"] == "INV-DEMO-0001"
    creates_before = len(transport.created)

    # Gui lai dung file -> idempotent replay, khong tao trung
    r2 = kernel.invoke(api_key=ADMIN_KEY, tool_name="extract_and_create_draft_vendor_bill", args=args)
    assert r2["ok"] is True
    assert r2["data"]["idempotent_replay"] is True
    assert r2["data"]["odoo_record_id"] == move_id
    assert len(transport.created) == creates_before
    assert job_store.get_by_id(r1["data"]["job_id"]).status == "COMPLETED"


def test_vendor_unmatched_goes_triage(conninfo: str) -> None:
    # Kernel rieng voi res.partner rong: vendor 'NCC Demo Song Lam' khong khop
    # (FakeOdooTransport tra fixture khong loc domain -> can danh sach trong).
    settings = Settings(
        APP_ENV="sandbox",
        EXPECTED_ODOO_DB="odoo_sandbox",
        DATABASE_URL=conninfo,
        ADMIN_API_KEY=ADMIN_KEY,
        EMBEDDING_MODEL="deterministic-fake",
    )
    transport = FakeOdooTransport({}, db="odoo_sandbox")
    kernel = build_kernel(settings, adapter=OdooAdapter(transport))
    job_store = PostgresJobStore(conninfo)
    file_bytes = (SEED_DIR / "documents" / "invoice_amount_mismatch.json").read_bytes()
    key = compute_idempotency_key("sandbox", "vendor_bill", file_bytes)
    resp = kernel.invoke(
        api_key=ADMIN_KEY,
        tool_name="extract_and_create_draft_vendor_bill",
        args={
            "idempotency_key": key,
            "file_base64": base64.b64encode(file_bytes).decode(),
            "filename": "invoice_amount_mismatch.json",
            "source_channel": "cli_ingest",
        },
    )
    # NCC 'NCC Demo Song Lam' khong co trong fake fixtures -> NEEDS_TRIAGE
    assert resp["ok"] is False
    assert resp["error"]["code"] == "NEEDS_TRIAGE"
    job = job_store.get_by_idempotency_key("sandbox", key)
    assert job is not None and job.status == "NEEDS_TRIAGE"
    assert "VENDOR_UNMATCHED" in job.warnings


def test_try_takeover_atomic_and_stale(pg_kernel, conninfo: str) -> None:
    """TC-SEC-06 (tang Postgres): reclaim nguyen tu qua conditional UPDATE.

    - Job FAILED: dung 1 trong 2 caller song song reclaim duoc.
    - Job PROCESSING moi: khong ai reclaim duoc.
    - Job PROCESSING qua han: reclaim duoc (request cu chet giua chung).
    """
    import threading

    from odoo_governed.server.jobs import IngestionJob, new_job_id

    _k, _t, job_store = pg_kernel

    # 1) FAILED: 2 caller song song -> dung 1 thang.
    job = job_store.insert(
        IngestionJob(
            job_id=new_job_id(),
            env="sandbox",
            idempotency_key="pg-takeover-failed",
            doc_kind="vendor_bill",
            source_channel="t",
            status="FAILED",
        )
    )
    wins = [0, 0]
    barrier = threading.Barrier(3)

    def racer(i: int) -> None:
        barrier.wait()
        wins[i] = int(job_store.try_takeover(job.job_id, stale_after_s=300))

    threads = [threading.Thread(target=racer, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    barrier.wait()
    for t in threads:
        t.join(timeout=30)
    assert sum(wins) == 1, f"mong doi dung 1 winner, nhan {wins}"

    # 2) Job vua tro thanh PROCESSING (fresh) -> khong reclaim duoc.
    assert job_store.try_takeover(job.job_id, stale_after_s=300) is False

    # 3) Job PROCESSING qua han -> reclaim duoc.
    with psycopg.connect(conninfo, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE ingestion_jobs SET updated_at = NOW() - interval '1 hour' WHERE job_id=%s",
            (job.job_id,),
        )
    assert job_store.try_takeover(job.job_id, stale_after_s=300) is True
    assert job_store.get_by_id(job.job_id).status == "PROCESSING"
