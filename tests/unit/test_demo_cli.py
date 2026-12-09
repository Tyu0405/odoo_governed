"""Unit tests cho helpers cua cli/demo.py + luong seed gia lap (khong can docker)."""

from __future__ import annotations

import subprocess

import pytest

import odoo_governed.cli.demo as demo
from odoo_governed.config import Settings


@pytest.fixture(autouse=True)
def _sandbox_db_pw(monkeypatch) -> None:
    """SANDBOX_ODOO_DB_PASSWORD la bat buoc - khong co default trong source."""
    monkeypatch.setenv("SANDBOX_ODOO_DB_PASSWORD", "test_only_pw")


def test_check_local_url() -> None:
    assert demo._check_local_url("http://127.0.0.1:18069") is None
    assert demo._check_local_url("http://localhost:8069") is None
    assert demo._check_local_url("http://odoo:8069") is None
    assert demo._check_local_url("http://10.9.9.9:8069") is not None
    assert demo._check_local_url("https://prod.example.com") is not None


def test_parse_gov_lines() -> None:
    g = demo._parse_gov_lines("GOV_ABORT=governed.env='prod'\n")
    assert g["abort"] == "governed.env='prod'"
    g2 = demo._parse_gov_lines('GOV_SVC_APIKEY=k1\nGOV_RESULT {"x":2}\n')
    assert g2["apikey"] == "k1"
    assert g2["result"] == '{"x":2}'


def test_write_env_file(tmp_path, monkeypatch) -> None:
    env_file = tmp_path / ".env.sandbox"
    env_file.write_text("ODOO_BASE_URL=http://x\nODOO_SERVICE_API_KEY=OLD\n", encoding="utf-8")
    monkeypatch.setattr(demo, "ENV_FILE", env_file)
    monkeypatch.setattr(demo, "ENV_EXAMPLE", tmp_path / "missing.example")
    demo._write_env_file({"ODOO_SERVICE_API_KEY": "NEW", "EXPECTED_ODOO_DB": "db1"})
    text = env_file.read_text()
    assert "ODOO_SERVICE_API_KEY=NEW" in text
    assert "EXPECTED_ODOO_DB=db1" in text
    assert "ODOO_BASE_URL=http://x" in text


def _sandbox_settings() -> Settings:
    return Settings(
        APP_ENV="sandbox",
        ODOO_BASE_URL="http://127.0.0.1:18069",
        EXPECTED_ODOO_DB="odoo_sandbox",
        ODOO_SERVICE_API_KEY="",
    )


def test_demo_seed_full_fake_flow(monkeypatch, tmp_path, capsys) -> None:
    """Seed chay het luong voi docker/Odoo gia lap - khong cham mang/docker."""
    monkeypatch.setattr(demo.shutil, "which", lambda n: "/usr/bin/docker")
    monkeypatch.setattr(demo, "_wait_health", lambda u: True)
    monkeypatch.setattr(demo, "ENV_FILE", tmp_path / ".env.sandbox")
    monkeypatch.setattr(demo, "ENV_EXAMPLE", tmp_path / ".env.sandbox.example")
    (tmp_path / ".env.sandbox.example").write_text("A=1\n", encoding="utf-8")

    calls: list[list[str]] = []

    def fake_run(cmd, *, timeout, input_text=None):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    def fake_shell(compose, db, script, envvars):
        return 0, 'GOV_SVC_APIKEY=KEY42\nGOV_RESULT {"svc_uid":3}'

    class _FakeAdapter:
        def __init__(self, t) -> None:
            pass

        def get_governed_env(self):
            return "sandbox"

    monkeypatch.setattr(demo, "_run", fake_run)
    monkeypatch.setattr(demo, "_odoo_shell", fake_shell)
    monkeypatch.setattr(demo, "_install_addon", lambda c, db: (True, "ok"))
    monkeypatch.setattr(demo, "OdooAdapter", _FakeAdapter)
    monkeypatch.setattr(demo, "Json2Transport", lambda *a, **k: object())

    code = demo.demo_seed(_sandbox_settings())
    captured = capsys.readouterr()
    assert code == 0, captured.err
    assert (tmp_path / ".env.sandbox").read_text().find("ODOO_SERVICE_API_KEY=KEY42") >= 0
    # SRS 7.2: khong bao gio in API key ra stdout/stderr.
    assert "KEY42" not in captured.out
    assert "KEY42" not in captured.err


def test_demo_seed_checks_local_url_before_transport(monkeypatch, capsys) -> None:
    """URL khong local phai bi chan TRUOC khi tao transport/nao mang."""
    settings = Settings(
        APP_ENV="sandbox",
        ODOO_BASE_URL="https://prod.example.com",
        EXPECTED_ODOO_DB="Production",
        ODOO_SERVICE_API_KEY="real-key",
    )

    def _no_transport(*a, **k):
        raise AssertionError("transport khong duoc tao khi URL khong local")

    monkeypatch.setattr(demo, "Json2Transport", _no_transport)
    monkeypatch.setattr(demo.shutil, "which", lambda n: None)  # docker cung khong can
    code = demo.demo_seed(settings)
    assert code == 2
    assert "prod.example.com" in capsys.readouterr().err


def test_cmd_demo_reset_checks_local_url_before_probe(monkeypatch, capsys) -> None:
    """cmd_demo (reset) cung phai chan URL khong local truoc khi probe governed.env."""
    import argparse

    import odoo_governed.cli.main as cli_main

    settings = Settings(
        APP_ENV="sandbox",
        ODOO_BASE_URL="https://prod.example.com",
        EXPECTED_ODOO_DB="Production",
        ODOO_SERVICE_API_KEY="real-key",
    )
    monkeypatch.setattr(cli_main, "get_settings", lambda: settings)

    def _no_adapter(s):
        raise AssertionError("adapter khong duoc tao khi URL khong local")

    monkeypatch.setattr(cli_main, "_adapter_from", _no_adapter)
    code = cli_main.cmd_demo(argparse.Namespace(demo_cmd="reset"))
    assert code == 2
    assert "prod.example.com" in capsys.readouterr().err


def test_demo_seed_aborted_in_odoo(monkeypatch, capsys) -> None:
    monkeypatch.setattr(demo.shutil, "which", lambda n: "/usr/bin/docker")
    monkeypatch.setattr(demo, "_wait_health", lambda u: True)
    monkeypatch.setattr(
        demo, "_run", lambda *a, **k: subprocess.CompletedProcess(a[0], 0, stdout="", stderr="")
    )
    monkeypatch.setattr(demo, "_install_addon", lambda c, db: (True, "ok"))
    monkeypatch.setattr(demo, "_odoo_shell", lambda *a, **k: (0, "GOV_ABORT=governed.env='prod'"))
    code = demo.demo_seed(_sandbox_settings())
    assert code == 2
    assert "prod" in capsys.readouterr().err


def test_demo_reset_flow(monkeypatch, capsys) -> None:
    monkeypatch.setattr(demo.shutil, "which", lambda n: "/usr/bin/docker")
    monkeypatch.setattr(
        demo,
        "_odoo_shell",
        lambda *a, **k: (0, 'GOV_RESULT {"deleted":{"crm.lead":2}}'),
    )
    code = demo.demo_reset(_sandbox_settings(), odoo_env="sandbox")
    assert code == 0


def test_demo_seed_needs_db_password(monkeypatch, capsys) -> None:
    """Thieu SANDBOX_ODOO_DB_PASSWORD -> DEMO_ERROR fail-closed (khong default)."""
    monkeypatch.delenv("SANDBOX_ODOO_DB_PASSWORD", raising=False)
    monkeypatch.setattr(demo.shutil, "which", lambda n: "/usr/bin/docker")
    code = demo.demo_seed(_sandbox_settings())
    assert code == 2
    assert "SANDBOX_ODOO_DB_PASSWORD" in capsys.readouterr().err


def test_db_password_placeholder_change_me_rejected(monkeypatch, capsys) -> None:
    """Gia tri CHANGE_ME trong env cung bi tu choi nhu chua dat."""
    monkeypatch.setenv("SANDBOX_ODOO_DB_PASSWORD", "CHANGE_ME")
    code = demo.demo_seed(_sandbox_settings())
    assert code == 2
    assert "SANDBOX_ODOO_DB_PASSWORD" in capsys.readouterr().err


def test_demo_reset_needs_db_password(monkeypatch, capsys) -> None:
    monkeypatch.delenv("SANDBOX_ODOO_DB_PASSWORD", raising=False)
    code = demo.demo_reset(_sandbox_settings(), odoo_env="sandbox")
    assert code == 2
    assert "SANDBOX_ODOO_DB_PASSWORD" in capsys.readouterr().err


def test_odoo_db_args_fail_closed(monkeypatch) -> None:
    """Backstop: _odoo_db_args tu raise neu thieu env (ke ca khi bo qua check)."""
    monkeypatch.delenv("SANDBOX_ODOO_DB_PASSWORD", raising=False)
    with pytest.raises(RuntimeError, match="SANDBOX_ODOO_DB_PASSWORD"):
        demo._odoo_db_args()
    monkeypatch.setenv("SANDBOX_ODOO_DB_PASSWORD", "pw1")
    args = demo._odoo_db_args()
    assert args[args.index("--db_password") + 1] == "pw1"
