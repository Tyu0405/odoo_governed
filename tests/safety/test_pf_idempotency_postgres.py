"""pf_write_idempotency (migration 0006): GRANT mcp_app_role + claim-first.

Kiem chung PostgresPfIdempotencyStore chay duoc bang quyen toi thieu cua
mcp_app_role nhu prod (SELECT/INSERT/UPDATE, khong DELETE).

Chi chay khi GOV_TEST_DATABASE_URL tro toi pgvector/pgvector:pg16.
Mac dinh skip: `pytest -m 'not postgres'`.
"""

from __future__ import annotations

import os
import re
import uuid

import psycopg
import pytest

from odoo_governed.db.migrate import apply_migrations
from odoo_governed.store.pg import PostgresPfIdempotencyStore

pytestmark = pytest.mark.postgres

DB_URL = os.environ.get("GOV_TEST_DATABASE_URL", "")


@pytest.fixture(scope="module")
def conninfo() -> str:
    if not DB_URL:
        pytest.skip("GOV_TEST_DATABASE_URL chua set - can pgvector/pgvector:pg16")
    return DB_URL


@pytest.fixture(scope="module")
def app_conninfo(conninfo: str) -> str:
    """conninfo dang nhap bang mcp_app_role - dung quyen toi thieu nhu prod."""
    apply_migrations(conninfo)
    with psycopg.connect(conninfo, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("ALTER ROLE mcp_app_role LOGIN PASSWORD 'test_only_pw'")
    return re.sub(r"(?<=//)[^@/]+(?=@)", "mcp_app_role:test_only_pw", conninfo)


def test_idem_claim_complete_replay(app_conninfo: str) -> None:
    """mcp_app_role: claim (INSERT) -> complete (UPDATE) -> replay/get (SELECT)."""
    store = PostgresPfIdempotencyStore(app_conninfo)
    key = f"pg-idem-{uuid.uuid4().hex[:12]}"
    first = store.claim("sandbox", "kid-pf-test", "pf_add_transaction", key)
    assert first.status == "claimed"

    store.complete("sandbox", "kid-pf-test", "pf_add_transaction", key, {"state": {"total": 1}})

    second = store.claim("sandbox", "kid-pf-test", "pf_add_transaction", key)
    assert second.status == "replay"
    assert second.result == {"state": {"total": 1}}
    assert store.get("sandbox", "kid-pf-test", "pf_add_transaction", key) == {"state": {"total": 1}}


def test_idem_pending_claim_not_replayed(app_conninfo: str) -> None:
    """Claim thu hai khi hang con pending (chua complete) -> 'pending', khong ghi."""
    store = PostgresPfIdempotencyStore(app_conninfo)
    key = f"pg-idem-{uuid.uuid4().hex[:12]}"
    assert store.claim("sandbox", "kid-pf-test", "pf_set_budget", key).status == "claimed"
    second = store.claim("sandbox", "kid-pf-test", "pf_set_budget", key)
    assert second.status == "pending"


def test_idem_delete_denied_for_app_role(app_conninfo: str) -> None:
    """mcp_app_role khong co quyen DELETE tren pf_write_idempotency."""
    store = PostgresPfIdempotencyStore(app_conninfo)
    key = f"pg-idem-{uuid.uuid4().hex[:12]}"
    store.claim("sandbox", "kid-pf-test", "pf_add_transaction", key)
    with (
        psycopg.connect(app_conninfo) as conn,
        conn.cursor() as cur,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        cur.execute("DELETE FROM pf_write_idempotency WHERE idem_key = %s", (key,))
