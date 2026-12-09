"""TC-ENV-01 (tang process that): `odoo-gov serve` fail-fast
ENV_MISMATCH_FATAL (exit != 0) khi APP_ENV / EXPECTED_ODOO_DB khong khop
marker tren Odoo THAT (governed.env=sandbox).

Test nay chay serve trong subprocess that, truoc khi MCP server bind.
"""

from __future__ import annotations

import subprocess

import pytest

from tests.safety.conftest import ODOO_DB, ODOO_KEY, ODOO_URL, gov_cli

pytestmark = [
    pytest.mark.odoo,
    pytest.mark.skipif(not (ODOO_URL and ODOO_KEY), reason="chua co GOV_TEST_ODOO_URL/KEY"),
]


def _env(**over: str) -> dict[str, str]:
    env = {
        "APP_ENV": "sandbox",
        "PROD_LOCK": "false",
        "EXPECTED_ODOO_DB": ODOO_DB,
        "ODOO_BASE_URL": ODOO_URL,
        "ODOO_SERVICE_API_KEY": ODOO_KEY,
        # Khong can DB cho env guard (check chay truoc khi dung kernel).
        "DATABASE_URL": "",
        "MCP_TRANSPORT": "stdio",
    }
    env.update(over)
    return env


def test_serve_exits_nonzero_on_app_env_mismatch() -> None:
    """APP_ENV=prod trong khi Odoo danh dau governed.env=sandbox."""
    proc = gov_cli(["serve"], _env(APP_ENV="prod", PROD_LOCK="true"))
    assert proc.returncode != 0
    assert "ENV_MISMATCH_FATAL" in proc.stderr


def test_serve_exits_nonzero_on_db_mismatch() -> None:
    """EXPECTED_ODOO_DB tro nham DB khong ton tai -> fail-fast, exit != 0.

    Json2Transport dung EXPECTED_ODOO_DB lam header X-Odoo-Database nen
    nhanh DB-mismatch trong verify_environment duoc cover bang unit test
    (fake adapter); o tang that, tro vao DB khong ton tai cung fail-fast
    (ODOO_UNAVAILABLE/ENV_MISMATCH_FATAL), khong bao gio start server.
    """
    proc = gov_cli(["serve"], _env(EXPECTED_ODOO_DB="odoo_prod_real"))
    assert proc.returncode != 0
    assert "ENV_MISMATCH_FATAL" in proc.stderr or "ODOO_UNAVAILABLE" in proc.stderr, proc.stderr


def test_serve_guard_passes_when_env_matches() -> None:
    """Control: env khop -> vuot qua guard (server vao vong lap serve).

    Serve stdio co the block cho request -> dau hieu quan trong la stderr
    KHONG co ENV_MISMATCH_FATAL (ke ca khi process timeout vi dang listen).
    """
    try:
        proc = gov_cli(["serve"], _env())
        stderr = proc.stderr
    except subprocess.TimeoutExpired as exc:
        stderr = (exc.stderr or b"").decode() if isinstance(exc.stderr, bytes) else (exc.stderr or "")
    assert "ENV_MISMATCH_FATAL" not in stderr, stderr
    assert "CONFIG_ERROR" not in stderr, stderr
