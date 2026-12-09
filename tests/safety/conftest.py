"""Fixtures/helpers rieng cho bo test an toan SRS muc 9 (TC-SEC-*, TC-ENV-*).

Moi test trong thu muc nay tu dong gan marker `safety` -> chay rieng bang:
    pytest -m safety
Ket hop marker muc truy cap:
    pytest -m "safety"                # toan bo (skip phan can env khi thieu var)
    pytest -m "safety and not postgres and not odoo"   # chi phan CI chay duoc
    pytest -m "safety and postgres"   # can GOV_TEST_DATABASE_URL
    pytest -m "safety and odoo"       # can GOV_TEST_ODOO_URL + GOV_TEST_ODOO_KEY

Bien moi truong can thiet (sandbox that):
- GOV_TEST_ODOO_URL   : http://127.0.0.1:18069
- GOV_TEST_ODOO_DB    : odoo_sandbox
- GOV_TEST_ODOO_KEY   : API key cua svc_odoo_governed (lay tu `odoo-gov demo seed`)
- GOV_TEST_DATABASE_URL     : Postgres co migrations (pgvector)
- GOV_TEST_ODOO_DB_CONTAINER: container Postgres cua Odoo (verify qua psql),
                              mac dinh "odoo-gov-sandbox-odoo-db-1"
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

ODOO_URL = os.environ.get("GOV_TEST_ODOO_URL", "")
ODOO_DB = os.environ.get("GOV_TEST_ODOO_DB", "odoo_sandbox")
ODOO_KEY = os.environ.get("GOV_TEST_ODOO_KEY", "")
PG_URL = os.environ.get("GOV_TEST_DATABASE_URL", "")
ODOO_DB_CONTAINER = os.environ.get("GOV_TEST_ODOO_DB_CONTAINER", "odoo-gov-sandbox-odoo-db-1")


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Auto-marker `safety` cho moi test thu muc tests/safety/."""
    for item in items:
        if "safety" in item.path.parts:
            item.add_marker(pytest.mark.safety)


def odoo_ready() -> bool:
    return bool(ODOO_URL and ODOO_KEY)


def pg_ready() -> bool:
    return bool(PG_URL)


def is_access_denied(status: int, body: Any) -> bool:
    """Odoo JSON-2 tra AccessError: HTTP 4xx + name 'odoo.exceptions.AccessError'."""
    if status < 400 or not isinstance(body, dict):
        return False
    name = str(body.get("name") or "")
    message = str(body.get("message") or "")
    return "AccessError" in name or "access" in message.lower()


class RawOdoo:
    """Client JSON-2 tho voi credential svc_odoo_governed.

    Goi TRUC TIEP endpoint Odoo - KHONG di qua allowlist cua OdooAdapter,
    de kiem chung defense-in-depth (SRS 7.1, TC-SEC-02/03).
    """

    def __init__(self) -> None:
        self._client = httpx.Client(
            base_url=ODOO_URL,
            timeout=15.0,
            headers={
                "Authorization": f"bearer {ODOO_KEY}",
                "X-Odoo-Database": ODOO_DB,
                "Content-Type": "application/json",
            },
        )

    def call(self, model: str, method: str, **kwargs: Any) -> tuple[int, Any]:
        """Tra (status_code, body_json). ids truyen qua kwargs['ids']."""
        resp = self._client.post(f"/json/2/{model}/{method}", json=kwargs)
        try:
            return resp.status_code, resp.json()
        except ValueError:
            return resp.status_code, {"name": "", "message": resp.text[:300]}

    def create(self, model: str, vals: dict[str, Any]) -> int:
        status, body = self.call(model, "create", vals_list=[vals])
        assert status == 200, f"create {model} that bai: {status} {body}"
        return int(body[0] if isinstance(body, list) else body)

    def search_read(
        self, model: str, domain: list[Any], fields: list[str], *, limit: int = 50
    ) -> list[dict[str, Any]]:
        status, body = self.call(model, "search_read", domain=domain, fields=fields, limit=limit)
        assert status == 200, f"search_read {model} that bai: {status} {body}"
        return list(body or [])

    def state(self, model: str, rec_id: int) -> str:
        rows = self.search_read(model, [["id", "=", rec_id]], ["state"], limit=1)
        assert rows, f"{model}#{rec_id} khong ton tai"
        return str(rows[0]["state"])

    def search_count(self, model: str, domain: list[Any]) -> int:
        status, body = self.call(model, "search_count", domain=domain)
        assert status == 200, f"search_count {model} that bai: {status} {body}"
        return int(body)


def odoo_db_sql(sql: str) -> str:
    """Query truc tiep DB Odoo qua psql trong container (muc superuser).

    CHI dung de VERIFY ket qua test (vd dem mail.mail, tao ban ghi posted
    cho TC-SEC-03) - moi hanh dong bi kiem tra van di qua JSON-2 cua svc.
    """
    proc = subprocess.run(
        ["docker", "exec", ODOO_DB_CONTAINER, "psql", "-U", "odoo", "-d", ODOO_DB, "-tAc", sql],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"psql loi: {proc.stderr[:400]}")
    return proc.stdout.strip()


def gov_cli(args: list[str], env_overrides: dict[str, str]) -> subprocess.CompletedProcess:
    """Chay `odoo-gov` CLI trong subprocess that (process boundary cho TC-ENV)."""
    env = dict(os.environ)
    env.update(env_overrides)
    return subprocess.run(
        [
            sys.executable,
            "-c",
            "from odoo_governed.cli.main import main; raise SystemExit(main())",
            *args,
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        text=True,
        timeout=120,
        check=False,
    )


@pytest.fixture
def raw_odoo() -> RawOdoo:
    return RawOdoo()
