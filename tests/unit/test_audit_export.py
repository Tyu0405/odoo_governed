"""Unit tests cho audit export/verify (khong can Postgres)."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

import odoo_governed.cli.main as cli_main
from odoo_governed.audit.export import (
    export_rows,
    parse_iso_utc,
    verify_manifest,
)
from odoo_governed.config import Settings
from odoo_governed.errors import GovernedError

TS_FROM = datetime(2027, 1, 1, tzinfo=UTC)
TS_TO = datetime(2027, 2, 1, tzinfo=UTC)


def _rows(n: int, env: str = "sandbox") -> list[dict]:
    return [
        {
            "audit_id": i + 1,
            "trace_id": f"trc_{i:04d}",
            "timestamp_utc": f"2027-01-{10 + i:02d}T00:00:00Z",
            "env": env,
            "caller_id": "caller-1",
            "caller_role": "auditor",
            "tool_name": "search_partners",
            "tool_tier": "tier0_read",
            "input_sha256": "h" * 64,
            "sanitized_args": {"limit": 5},
            "policy_decision": "ALLOW",
            "deny_reason": None,
            "odoo_model": "res.partner",
            "odoo_record_id": None,
            "citations_used": [],
            "egress_provider": "local",
            "latency_ms": 3,
            "status": "SUCCESS",
            "error_code": None,
        }
        for i in range(n)
    ]


def _export(tmp_path: Path, fmt: str = "jsonl.gz", n: int = 3):
    return export_rows(
        iter(_rows(n)),
        tmp_path,
        env="sandbox",
        ts_from=TS_FROM,
        ts_to=TS_TO,
        fmt=fmt,
        exported_at=datetime(2027, 2, 5, tzinfo=UTC),
    )


def test_parse_iso_utc() -> None:
    assert parse_iso_utc("2027-01-01").tzinfo == UTC
    assert parse_iso_utc("2027-01-01T00:00:00Z") == TS_FROM
    assert parse_iso_utc("2027-01-01T07:00:00+07:00") == TS_FROM
    with pytest.raises(GovernedError):
        parse_iso_utc("khong-phai-iso")


def test_export_jsonl_format(tmp_path: Path) -> None:
    res = _export(tmp_path, fmt="jsonl")
    lines = res.data_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    parsed = [json.loads(line) for line in lines]
    assert [r["audit_id"] for r in parsed] == [1, 2, 3]
    assert res.data_path.name == "audit_logs_sandbox_20270101T000000Z_20270201T000000Z.jsonl"


def test_export_gzip(tmp_path: Path) -> None:
    res = _export(tmp_path, fmt="jsonl.gz")
    assert res.data_path.suffix == ".gz"
    with gzip.open(res.data_path, "rt", encoding="utf-8") as f:
        lines = f.read().splitlines()
    assert len(lines) == 3
    assert json.loads(lines[0])["trace_id"] == "trc_0000"


def test_manifest_contents(tmp_path: Path) -> None:
    res = _export(tmp_path)
    m = json.loads(res.manifest_path.read_text(encoding="utf-8"))
    assert m["schema_version"] == 1
    assert m["tool"]["name"] == "odoo-gov"
    assert m["env"] == "sandbox"
    assert m["from"] == "2027-01-01T00:00:00Z"
    assert m["to"] == "2027-02-01T00:00:00Z"
    assert m["row_count"] == 3
    assert m["first"] == {"audit_id": 1, "timestamp_utc": "2027-01-10T00:00:00Z"}
    assert m["last"] == {"audit_id": 3, "timestamp_utc": "2027-01-12T00:00:00Z"}
    f = m["files"][0]
    assert f["sha256"] == hashlib.sha256(res.data_path.read_bytes()).hexdigest()
    assert f["bytes"] == res.data_path.stat().st_size
    assert f["rows"] == 3


def test_verify_ok(tmp_path: Path) -> None:
    res = _export(tmp_path)
    assert verify_manifest(res.manifest_path) == []


def test_verify_detects_tampered_file(tmp_path: Path) -> None:
    res = _export(tmp_path, fmt="jsonl")
    with open(res.data_path, "ab") as f:
        f.write(b'{"audit_id": 99}\n')
    problems = verify_manifest(res.manifest_path)
    assert any("sha256" in p for p in problems)
    assert any("so dong lech" in p for p in problems)


def test_verify_missing_file(tmp_path: Path) -> None:
    res = _export(tmp_path)
    res.data_path.unlink()
    problems = verify_manifest(res.manifest_path)
    assert f"thieu file: {res.data_path.name}" in problems
    assert any("row_count" in p for p in problems)


def test_no_overwrite(tmp_path: Path) -> None:
    _export(tmp_path)
    with pytest.raises(GovernedError, match="khong ghi de"):
        _export(tmp_path)


def test_empty_range_still_exports(tmp_path: Path) -> None:
    res = export_rows(iter([]), tmp_path, env="sandbox", ts_from=TS_FROM, ts_to=TS_TO, fmt="jsonl")
    assert res.manifest["row_count"] == 0
    assert res.manifest["first"] is None
    assert verify_manifest(res.manifest_path) == []


def _export_ns(env: str, out: Path) -> argparse.Namespace:
    return argparse.Namespace(
        audit_cmd="export",
        env=env,
        ts_from="2027-01-01T00:00:00Z",
        ts_to="2027-02-01T00:00:00Z",
        out=str(out),
        format="jsonl.gz",
    )


def test_cmd_audit_export_env_mismatch(monkeypatch, capsys, tmp_path: Path) -> None:
    monkeypatch.setattr(
        cli_main,
        "get_settings",
        lambda: Settings(APP_ENV="sandbox", DATABASE_URL="postgresql://x"),
    )
    code = cli_main.cmd_audit(_export_ns("prod", tmp_path))
    assert code == 2
    assert "ENV_MISMATCH" in capsys.readouterr().err


def test_cmd_audit_export_missing_db(monkeypatch, capsys, tmp_path: Path) -> None:
    monkeypatch.setattr(cli_main, "get_settings", lambda: Settings(APP_ENV="sandbox"))
    code = cli_main.cmd_audit(_export_ns("sandbox", tmp_path))
    assert code == 2
    assert "DATABASE_URL" in capsys.readouterr().err


def test_cmd_audit_export_bad_range(monkeypatch, capsys, tmp_path: Path) -> None:
    monkeypatch.setattr(
        cli_main,
        "get_settings",
        lambda: Settings(APP_ENV="sandbox", DATABASE_URL="postgresql://x"),
    )
    ns = _export_ns("sandbox", tmp_path)
    ns.ts_to = "2027-01-01T00:00:00Z"
    assert cli_main.cmd_audit(ns) == 2
    assert "--from phai truoc --to" in capsys.readouterr().err


def test_cmd_audit_verify_exit_codes(capsys, tmp_path: Path) -> None:
    res = _export(tmp_path, fmt="jsonl")
    assert cli_main.cmd_audit(argparse.Namespace(audit_cmd="verify", manifest=str(res.manifest_path))) == 0
    with open(res.data_path, "ab") as f:
        f.write(b"{}\n")
    assert cli_main.cmd_audit(argparse.Namespace(audit_cmd="verify", manifest=str(res.manifest_path))) == 1
    assert "VERIFY_FAIL" in capsys.readouterr().err
