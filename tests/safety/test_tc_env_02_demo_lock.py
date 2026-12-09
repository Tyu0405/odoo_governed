"""TC-ENV-02: khoa cung `odoo-gov demo seed/reset` tren prod (FR-ENV-03)."""

from __future__ import annotations

import odoo_governed.cli.demo as demo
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


def test_seed_allowed_without_marker_yet() -> None:
    """Lan seed dau tien: DB chua co marker (None) van duoc phep."""
    ok, _ = demo.demo_seed_allowed("sandbox", None, False)
    assert ok
    ok2, _ = demo.demo_seed_allowed("sandbox", "prod", False)
    assert not ok2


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


def test_cli_demo_seed_locked_on_prod(monkeypatch, capsys) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("PROD_LOCK", "true")
    code = cli.main(["demo", "seed"])
    assert code == 3
    assert "DEMO_LOCKED" in capsys.readouterr().err


def test_cli_seed_refuses_non_local_url(monkeypatch, capsys) -> None:
    """ODOO_BASE_URL tro vao host khong phai local -> tu choi truoc docker."""
    monkeypatch.setenv("APP_ENV", "sandbox")
    monkeypatch.delenv("PROD_LOCK", raising=False)
    monkeypatch.setenv("ODOO_BASE_URL", "http://10.0.0.5:8069")
    monkeypatch.delenv("ODOO_SERVICE_API_KEY", raising=False)
    code = cli.main(["demo", "seed"])
    assert code == 2
    assert "local" in capsys.readouterr().err


def test_cli_seed_fails_without_docker(monkeypatch, capsys) -> None:
    monkeypatch.setenv("APP_ENV", "sandbox")
    monkeypatch.delenv("PROD_LOCK", raising=False)
    monkeypatch.delenv("ODOO_SERVICE_API_KEY", raising=False)
    monkeypatch.setattr(demo.shutil, "which", lambda name: None)
    code = cli.main(["demo", "seed"])
    assert code == 2
    assert "docker" in capsys.readouterr().err
