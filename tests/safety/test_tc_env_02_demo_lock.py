"""TC-ENV-02: khoa cung `odoo-gov demo seed/reset` tren prod (FR-ENV-03)."""

from __future__ import annotations

import odoo_governed.cli.main as cli


def test_demo_locked_on_prod_env() -> None:
    ok, reason = cli.demo_reset_allowed("prod", "prod", False)
    assert not ok and "APP_ENV" in reason


def test_demo_locked_by_prod_lock() -> None:
    ok, reason = cli.demo_reset_allowed("sandbox", "sandbox", True)
    assert not ok and "PROD_LOCK" in reason


def test_demo_locked_when_odoo_env_not_sandbox() -> None:
    ok, _ = cli.demo_reset_allowed("sandbox", "prod", False)
    assert not ok
    ok2, _ = cli.demo_reset_allowed("sandbox", None, False)
    assert not ok2


def test_demo_allowed_only_when_all_conditions() -> None:
    ok, _ = cli.demo_reset_allowed("sandbox", "sandbox", False)
    assert ok


def test_cli_demo_reset_refuses_on_prod(monkeypatch, capsys) -> None:
    """Chay CLI tren APP_ENV=prod -> exit != 0, khong ghi gi."""
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("PROD_LOCK", "true")
    monkeypatch.setenv("EXPECTED_ODOO_DB", "odoo_prod_db")
    monkeypatch.setattr(cli, "_adapter_from", lambda s: _FakeAdapter("prod"))


class _FakeAdapter:
    def __init__(self, env: str) -> None:
        self._env = env

    def get_governed_env(self) -> str:
        return self._env


def test_cli_demo_reset_exit_code(monkeypatch, capsys) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("PROD_LOCK", "true")
    monkeypatch.setenv("EXPECTED_ODOO_DB", "odoo_prod_db")
    monkeypatch.setattr(cli, "_adapter_from", lambda s: _FakeAdapter("prod"))
    code = cli.main(["demo", "reset"])
    assert code == 3
    assert "DEMO_LOCKED" in capsys.readouterr().err


def test_cli_demo_seed_ok_on_sandbox(monkeypatch) -> None:
    monkeypatch.setenv("APP_ENV", "sandbox")
    monkeypatch.delenv("PROD_LOCK", raising=False)
    monkeypatch.setattr(cli, "_adapter_from", lambda s: _FakeAdapter("sandbox"))
    assert cli.main(["demo", "seed"]) == 0
