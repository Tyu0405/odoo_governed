"""Postgres test cho `odoo-gov audit export/verify` (HOANGDN-227).

Chay tren CI voi pgvector service (GOV_TEST_DATABASE_URL). Seed audit rows
trai qua nhieu partition thang, export bang tai khoan chi-SELECT, verify
checksum/row_count va kiem chung audit_logs khong bi sua/xoa.
"""

from __future__ import annotations

import gzip
import json
import os
import re
from pathlib import Path

import psycopg
import pytest

from odoo_governed.audit.export import verify_manifest
from odoo_governed.cli.main import main as cli_main
from odoo_governed.db.migrate import apply_migrations

pytestmark = pytest.mark.postgres

DB_URL = os.environ.get("GOV_TEST_DATABASE_URL", "")
RO_ROLE = "gov_audit_ro_test"
RO_PW = "ro_test_pw"  # khong phai secret that - chi trong DB test CI


def _insert(conninfo: str, ts: str, *, env: str = "sandbox", trace: str) -> None:
    with psycopg.connect(conninfo) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO audit_logs (trace_id, timestamp_utc, env, caller_id, caller_role, "
            "tool_name, tool_tier, input_sha256, sanitized_args, policy_decision, "
            "latency_ms, status) "
            "VALUES (%s, %s, %s, 'tester', 'auditor', 'search_partners', 'tier0_read', "
            "'h', '{}', 'ALLOW', 1, 'SUCCESS')",
            (trace, ts, env),
        )


def _count(conninfo: str) -> int:
    with psycopg.connect(conninfo) as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM audit_logs")
        row = cur.fetchone()
    return int(row[0]) if row else 0


@pytest.fixture(scope="module")
def conninfo() -> str:
    if not DB_URL:
        pytest.skip("GOV_TEST_DATABASE_URL chua set - can pgvector/pgvector:pg16")
    apply_migrations(DB_URL)
    # Role chi-SELECT de chung minh export doc duoc bang quyen toi thieu.
    with psycopg.connect(DB_URL, autocommit=True) as conn, conn.cursor() as cur:
        ddl = (
            f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{RO_ROLE}') "  # noqa: S608 - ten role la hang test
            f"THEN CREATE ROLE {RO_ROLE} LOGIN; END IF; END $$"
        )
        cur.execute(ddl)  # role name la hang test, khong phai input
        cur.execute(f"ALTER ROLE {RO_ROLE} LOGIN PASSWORD '{RO_PW}'")
        cur.execute(f"GRANT SELECT ON audit_logs TO {RO_ROLE}")
    return DB_URL


def _ro_url(conninfo: str) -> str:
    return re.sub(r"(?<=//)[^@/]+(?=@)", f"{RO_ROLE}:{RO_PW}", conninfo)


def test_audit_export_postgres(conninfo: str, tmp_path: Path, monkeypatch) -> None:
    n0 = _count(conninfo)
    # Seed qua nhieu partition thang + 1 row env prod + rows sat bien.
    _insert(conninfo, "2026-12-15T00:00:00+00:00", trace="trc_exp_dec")
    _insert(conninfo, "2027-01-01T00:00:00+00:00", trace="trc_exp_jan_a")  # bien [from
    _insert(conninfo, "2027-01-15T00:00:00+00:00", trace="trc_exp_jan_b")
    _insert(conninfo, "2027-01-31T00:00:00+00:00", trace="trc_exp_jan_c")
    _insert(conninfo, "2027-02-01T00:00:00+00:00", trace="trc_exp_feb")  # bien to)
    _insert(conninfo, "2027-01-10T00:00:00+00:00", env="prod", trace="trc_exp_prod")

    monkeypatch.setenv("APP_ENV", "sandbox")
    monkeypatch.setenv("DATABASE_URL", conninfo)
    monkeypatch.setenv("AUDIT_EXPORT_DATABASE_URL", _ro_url(conninfo))
    out = tmp_path / "cold"
    rc = cli_main(
        [
            "audit",
            "export",
            "--from",
            "2027-01-01T00:00:00Z",
            "--to",
            "2027-02-01T00:00:00Z",
            "--out",
            str(out),
            "--env",
            "sandbox",
        ]
    )
    assert rc == 0

    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["env"] == "sandbox"
    assert manifest["row_count"] == 3  # chi rows Jan sandbox, nua mo [from, to)
    assert verify_manifest(out / "manifest.json") == []

    data_path = out / manifest["files"][0]["path"]
    with gzip.open(data_path, "rt", encoding="utf-8") as f:
        exported = [json.loads(line) for line in f]
    assert [r["trace_id"] for r in exported] == [
        "trc_exp_jan_a",
        "trc_exp_jan_b",
        "trc_exp_jan_c",
    ]  # thu tu on dinh (timestamp_utc, audit_id)
    assert manifest["first"]["timestamp_utc"] == "2027-01-01T00:00:00Z"

    # audit_logs append-only: +6 seed + 1 dong ghi nhan export, khong row nao mat.
    assert _count(conninfo) == n0 + 6 + 1
    with psycopg.connect(conninfo) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM audit_logs WHERE trace_id IN ('trc_exp_dec','trc_exp_feb','trc_exp_prod')"
        )
        assert cur.fetchone()[0] == 3
        cur.execute(
            "SELECT sanitized_args->>'row_count', sanitized_args->'files' "
            "FROM audit_logs WHERE tool_name = 'audit_export' ORDER BY audit_id DESC LIMIT 1"
        )
        row = cur.fetchone()
    assert row is not None and row[0] == "3"
    assert list(row[1].keys()) == [manifest["files"][0]["path"]]


def test_audit_export_no_overwrite(conninfo: str, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("APP_ENV", "sandbox")
    monkeypatch.setenv("DATABASE_URL", conninfo)
    argv = [
        "audit",
        "export",
        "--from",
        "2030-01-01T00:00:00Z",  # range trong, khong phu thuoc seed
        "--to",
        "2030-02-01T00:00:00Z",
        "--out",
        str(tmp_path / "cold2"),
        "--env",
        "sandbox",
        "--format",
        "jsonl",
    ]
    assert cli_main(argv) == 0
    assert cli_main(argv) == 2  # manifest.json + data file da ton tai
