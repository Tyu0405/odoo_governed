"""Unit tests cho `odoo-gov demo seed-pf` (P4-3) - luong gia lap, khong docker."""

from __future__ import annotations

import subprocess

import pytest

import odoo_governed.cli.demo as demo
import odoo_governed.cli.main as cli_main
from odoo_governed.config import Settings


@pytest.fixture(autouse=True)
def _sandbox_db_pw(monkeypatch) -> None:
    """SANDBOX_ODOO_DB_PASSWORD la bat buoc - khong co default trong source."""
    monkeypatch.setenv("SANDBOX_ODOO_DB_PASSWORD", "test_only_pw")


def _sandbox_settings() -> Settings:
    return Settings(
        APP_ENV="sandbox",
        ODOO_BASE_URL="http://127.0.0.1:18069",
        EXPECTED_ODOO_DB="odoo_sandbox",
        ODOO_SERVICE_API_KEY="",
    )


def _fake_addons_dir(tmp_path):
    addon = tmp_path / "addons" / "hsoft_personal_finance"
    addon.mkdir(parents=True)
    (addon / "__manifest__.py").write_text("{}", encoding="utf-8")
    return tmp_path / "addons"


def test_parse_gov_lines_pf_keys() -> None:
    g = demo._parse_gov_lines('GOV_PF_KEY_A=ka1\nGOV_PF_KEY_B=kb2\nGOV_RESULT {"A":{}}')
    assert g["pf_keys"] == {"A": "ka1", "B": "kb2"}
    assert g["result"] == '{"A":{}}'


def test_demo_seed_pf_needs_addons_path(monkeypatch, capsys) -> None:
    monkeypatch.delenv("ODOO_EXTRA_ADDONS_PATH", raising=False)
    code = demo.demo_seed_pf(_sandbox_settings())
    assert code == 2
    assert "ODOO_EXTRA_ADDONS_PATH" in capsys.readouterr().err


def test_demo_seed_pf_rejects_dir_without_module(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.setenv("ODOO_EXTRA_ADDONS_PATH", str(tmp_path))
    code = demo.demo_seed_pf(_sandbox_settings())
    assert code == 2
    assert "hsoft_personal_finance" in capsys.readouterr().err


def test_demo_seed_pf_locked_on_prod(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.setenv("ODOO_EXTRA_ADDONS_PATH", str(_fake_addons_dir(tmp_path)))
    settings = _sandbox_settings().model_copy(update={"app_env": "prod", "prod_lock": True})
    code = demo.demo_seed_pf(settings)
    assert code == 3
    assert "DEMO_LOCKED" in capsys.readouterr().err


def test_demo_seed_pf_full_fake_flow(monkeypatch, tmp_path, capsys) -> None:
    """seed-pf chay het luong voi docker/Odoo gia lap."""
    monkeypatch.setenv("ODOO_EXTRA_ADDONS_PATH", str(_fake_addons_dir(tmp_path)))
    monkeypatch.setattr(demo.shutil, "which", lambda n: "/usr/bin/docker")
    monkeypatch.setattr(demo, "_wait_health", lambda u: True)
    monkeypatch.setattr(demo, "ENV_FILE", tmp_path / ".env.sandbox")
    monkeypatch.setattr(demo, "ENV_EXAMPLE", tmp_path / ".env.sandbox.example")
    (tmp_path / ".env.sandbox.example").write_text("A=1\n", encoding="utf-8")

    calls: list[list[str]] = []

    def fake_run(cmd, *, timeout, input_text=None):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    def fake_shell(compose, db, script, envvars, extra_args=None):
        assert script.endswith("odoo_seed_pf.py")
        assert envvars.get("GOV_SET_MARKER") == "1"
        assert demo.PF_ADDONS_PATH_ARG in (extra_args or [])
        return 0, 'GOV_PF_KEY_A=KA1\nGOV_PF_KEY_B=KB2\nGOV_RESULT {"A":{"transactions":30}}'

    monkeypatch.setattr(demo, "_run", fake_run)
    monkeypatch.setattr(demo, "_odoo_shell", fake_shell)

    def fake_transport(*a, **k):
        class _T:
            def call(self, *a2, **k2):
                return {"uid": 21}

        return _T()

    monkeypatch.setattr(demo, "Json2Transport", fake_transport)

    code = demo.demo_seed_pf(_sandbox_settings())
    assert code == 0, capsys.readouterr().err
    # phai co buoc `odoo -i hsoft_personal_finance` voi addons-path mo rong
    install = [c for c in calls if "-i" in c]
    assert install and "hsoft_personal_finance" in install[0]
    assert demo.PF_ADDONS_PATH_ARG in install[0]
    env_text = (tmp_path / ".env.sandbox").read_text()
    assert "PF_USER_A_API_KEY=KA1" in env_text
    assert "PF_USER_B_API_KEY=KB2" in env_text
    # khong in API key ra stdout
    assert "KA1" not in capsys.readouterr().out


def test_demo_seed_pf_needs_db_password(monkeypatch, tmp_path, capsys) -> None:
    """Co addons dir hop le nhung thieu SANDBOX_ODOO_DB_PASSWORD -> fail-closed."""
    monkeypatch.setenv("ODOO_EXTRA_ADDONS_PATH", str(_fake_addons_dir(tmp_path)))
    monkeypatch.delenv("SANDBOX_ODOO_DB_PASSWORD", raising=False)
    monkeypatch.setattr(demo.shutil, "which", lambda n: "/usr/bin/docker")
    code = demo.demo_seed_pf(_sandbox_settings())
    assert code == 2
    assert "SANDBOX_ODOO_DB_PASSWORD" in capsys.readouterr().err


def test_cli_demo_seed_pf_dispatch(monkeypatch, capsys) -> None:
    """`demo seed-pf` dispatch toi demo_seed_pf."""
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("PROD_LOCK", "true")
    code = cli_main.main(["demo", "seed-pf"])
    assert code == 3
    assert "DEMO_LOCKED" in capsys.readouterr().err
