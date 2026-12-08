"""Test can Postgres + pgvector that (TC-SEC-02/03/14a).

Chi chay khi GOV_TEST_DATABASE_URL tro toi pgvector/pgvector:pg16.
Mac dinh skip: `pytest -m 'not postgres'`.
"""

from __future__ import annotations

import os
import re

import psycopg
import pytest

from odoo_governed.db.migrate import apply_migrations

pytestmark = pytest.mark.postgres

DB_URL = os.environ.get("GOV_TEST_DATABASE_URL", "")


@pytest.fixture(scope="module")
def conninfo() -> str:
    if not DB_URL:
        pytest.skip("GOV_TEST_DATABASE_URL chua set - can pgvector/pgvector:pg16")
    return DB_URL


def test_migrations_apply_cleanly(conninfo: str) -> None:
    applied = apply_migrations(conninfo)
    assert "0001_init.sql" in applied or applied == []  # idempotent


def test_tables_exist(conninfo: str) -> None:
    apply_migrations(conninfo)
    with psycopg.connect(conninfo) as conn, conn.cursor() as cur:
        cur.execute("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY 1")
        tables = {r[0] for r in cur.fetchall()}
    assert {
        "rag_documents",
        "rag_chunks",
        "ingestion_jobs",
        "audit_logs",
        "control_flags",
        "api_keys",
        "schema_migrations",
    } <= tables


def test_audit_append_only_role(conninfo: str) -> None:
    """TC-SEC-14a: role mcp_app_role bi tu choi UPDATE/DELETE tren audit_logs."""
    apply_migrations(conninfo)
    # Doi mat khau role cho test (khong phai secret that)
    with psycopg.connect(conninfo, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("ALTER ROLE mcp_app_role LOGIN PASSWORD 'test_only_pw'")

    app_url = re.sub(r"(?<=//)[^@/]+(?=@)", "mcp_app_role:test_only_pw", conninfo)
    with psycopg.connect(app_url) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO audit_logs (trace_id, env, caller_id, caller_role, tool_name, "
            "tool_tier, input_sha256, sanitized_args, policy_decision, latency_ms, status) "
            "VALUES ('trc_test', 'sandbox', 't', 't', 't', 'tier0_read', 'h', '{}', 'ALLOW', 1, 'SUCCESS')"
        )
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("UPDATE audit_logs SET caller_id='x' WHERE trace_id='trc_test'")
        conn.rollback()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("DELETE FROM audit_logs WHERE trace_id='trc_test'")
