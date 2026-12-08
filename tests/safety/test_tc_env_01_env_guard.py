"""TC-ENV-01: fail-fast khi APP_ENV/DB khong khop voi Odoo (FR-ENV-01)."""

from __future__ import annotations

import pytest

from odoo_governed.adapters.odoo.client import FakeOdooTransport, OdooAdapter
from odoo_governed.adapters.odoo.env_guard import verify_environment
from odoo_governed.errors import EnvMismatchFatal


def _adapter(governed_env: str | None, db: str) -> OdooAdapter:
    fixtures = {"ir.config_parameter": ([{"value": governed_env}] if governed_env else [])}
    return OdooAdapter(FakeOdooTransport(fixtures, db=db))


def test_matching_env_passes() -> None:
    verify_environment(
        app_env="sandbox",
        expected_odoo_db="odoo_sandbox",
        adapter=_adapter("sandbox", "odoo_sandbox"),
    )


def test_env_mismatch_fails_fast() -> None:
    """APP_ENV=sandbox nhung Odoo danh dau governed.env=prod -> ENV_MISMATCH_FATAL."""
    with pytest.raises(EnvMismatchFatal) as exc:
        verify_environment(
            app_env="sandbox",
            expected_odoo_db="odoo_sandbox",
            adapter=_adapter("prod", "odoo_sandbox"),
        )
    assert exc.value.code == "ENV_MISMATCH_FATAL"


def test_db_mismatch_fails_fast() -> None:
    """Tro nham DB prod that -> ENV_MISMATCH_FATAL."""
    with pytest.raises(EnvMismatchFatal):
        verify_environment(
            app_env="prod",
            expected_odoo_db="odoo_prod_db",
            adapter=_adapter("prod", "odoo_sandbox"),
        )


def test_missing_governed_env_fails_fast() -> None:
    with pytest.raises(EnvMismatchFatal):
        verify_environment(
            app_env="sandbox",
            expected_odoo_db="odoo_sandbox",
            adapter=_adapter(None, "odoo_sandbox"),
        )


def test_cli_serve_exits_nonzero_on_mismatch(monkeypatch, capsys) -> None:
    """`odoo-gov serve` in ENV_MISMATCH_FATAL va exit != 0 (mock adapter)."""
    import odoo_governed.cli.main as cli

    monkeypatch.setenv("APP_ENV", "sandbox")
    monkeypatch.setenv("EXPECTED_ODOO_DB", "odoo_sandbox")
    monkeypatch.delenv("PROD_LOCK", raising=False)
    monkeypatch.setattr(cli, "_adapter_from", lambda s: _adapter("prod", "odoo_sandbox"))
    code = cli.main(["serve", "--transport", "stdio"])
    assert code != 0
    assert "ENV_MISMATCH_FATAL" in capsys.readouterr().err
