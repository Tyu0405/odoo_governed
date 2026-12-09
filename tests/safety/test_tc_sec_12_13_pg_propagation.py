"""TC-SEC-12/13 (tang Postgres that): kill switch lan truyen qua
PostgresFlagStore co hieu luc <= 5 giay, khong can restart process.

Tinh huong: service dang chay (kernel dung PostgresFlagStore voi cache_ttl),
operator bat flag qua connection PG khac (tuong duong `odoo-gov killswitch`),
kernel phai chan tool trong <= 5s (cache_ttl mac dinh 2s) va audit log ghi
KILL_SWITCH_BLOCKED.

Chi chay khi GOV_TEST_DATABASE_URL tro toi pgvector/pgvector:pg16.
"""

from __future__ import annotations

import os
import time

import psycopg
import pytest

from odoo_governed.adapters.odoo.client import FakeOdooTransport, OdooAdapter
from odoo_governed.auth.keys import hash_api_key
from odoo_governed.config import Settings
from odoo_governed.db.migrate import apply_migrations
from odoo_governed.policy.killswitch import FULL_SHUTDOWN, GLOBAL_READ_ONLY
from odoo_governed.server.bootstrap import build_kernel
from odoo_governed.store.pg import PostgresFlagStore

pytestmark = pytest.mark.postgres

DB_URL = os.environ.get("GOV_TEST_DATABASE_URL", "")
KEY = "ogk_pgks_test_key"
MAX_PROPAGATION_S = 5.0


@pytest.fixture(scope="module")
def pg_setup():
    if not DB_URL:
        pytest.skip("GOV_TEST_DATABASE_URL chua set - can pgvector/pgvector:pg16")
    apply_migrations(DB_URL)
    with psycopg.connect(DB_URL, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM control_flags")
        cur.execute("DELETE FROM audit_logs")
        cur.execute(
            "INSERT INTO api_keys (env, key_sha256, caller_id, caller_role) "
            "VALUES ('sandbox', %s, 'pgks-tester', 'admin') "
            "ON CONFLICT (key_sha256) DO NOTHING",
            (hash_api_key(KEY),),
        )
    settings = Settings(
        APP_ENV="sandbox",
        EXPECTED_ODOO_DB="odoo_sandbox",
        DATABASE_URL=DB_URL,
        ODOO_BASE_URL="http://fake",
        ODOO_SERVICE_API_KEY="fake",
        ADMIN_API_KEY=KEY,
        KILL_SWITCH_CACHE_TTL=2.0,
        # Poll loop goi nhieu lan -> tat rate limit de test tap trung vao
        # lan truyen kill switch (rate limit la de muc rieng cua policy).
        RATE_LIMIT_TIER0_RPM=10_000_000,
        RATE_LIMIT_TIER1_RPM=10_000_000,
    )
    kernel = build_kernel(
        settings,
        adapter=OdooAdapter(
            FakeOdooTransport(
                {
                    "ir.config_parameter": [{"value": "sandbox"}],
                    "crm.tag": [{"id": 42, "name": "ai-draft"}],
                    "crm.lead": [],
                    "res.partner": [],
                    "product.product": [],
                    "account.move.read": [{"id": 1, "state": "draft"}],
                },
                db="odoo_sandbox",
            )
        ),
    )
    flag_writer = PostgresFlagStore(DB_URL)
    return kernel, flag_writer


def _invoke(kernel):
    return kernel.invoke(
        api_key=KEY,
        tool_name="create_draft_crm_lead",
        args={"idempotency_key": f"pgks-{time.time_ns()}", "name": "Lead KS"},
    )


def _wait_for(kernel, want_ok: bool) -> float:
    """Poll invoke cho toi khi trang thai khop; tra so giay da cho."""
    deadline = time.monotonic() + MAX_PROPAGATION_S + 1.0
    while time.monotonic() < deadline:
        resp = _invoke(kernel)
        if resp["ok"] == want_ok:
            return 0.0
        time.sleep(0.1)
    return -1.0


def test_kill_switch_pg_propagation_under_5s(pg_setup) -> None:
    kernel, flag_writer = pg_setup

    # Baseline: tier-1 chay binh thuong.
    assert _invoke(kernel)["ok"] is True

    # 1) GLOBAL_READ_ONLY: operator bat qua connection khac -> <=5s co hieu luc.
    flag_writer.set_flag(GLOBAL_READ_ONLY, "sandbox", True, reason="t", actor="operator")
    t0 = time.monotonic()
    deadline = t0 + MAX_PROPAGATION_S
    blocked = False
    while time.monotonic() < deadline:
        resp = _invoke(kernel)
        if not resp["ok"] and resp["error"]["code"] == "KILL_SWITCH_ACTIVE":
            blocked = True
            break
        time.sleep(0.1)
    elapsed = time.monotonic() - t0
    assert blocked, "kernel khong chan sau 5s du flag da bat tren PG"
    assert elapsed <= MAX_PROPAGATION_S
    # Tier-0 van chay khi chi GLOBAL_READ_ONLY.
    r0 = kernel.invoke(api_key=KEY, tool_name="search_partners", args={"query": "x"})
    assert r0["ok"] is True

    # 2) TOOL_DISABLE:<tool> -> <=5s.
    flag_writer.set_flag(GLOBAL_READ_ONLY, "sandbox", False, reason="t", actor="operator")
    flag_writer.set_flag("TOOL_DISABLE:create_draft_crm_lead", "sandbox", True, reason="t", actor="operator")
    t0 = time.monotonic()
    blocked = False
    while time.monotonic() - t0 < MAX_PROPAGATION_S:
        resp = _invoke(kernel)
        if not resp["ok"] and resp["error"]["code"] == "KILL_SWITCH_ACTIVE":
            blocked = True
            break
        time.sleep(0.1)
    assert blocked, "TOOL_DISABLE khong lan truyen <=5s"

    # 3) FULL_SHUTDOWN -> chan ca tier-0 trong <=5s.
    flag_writer.set_flag(FULL_SHUTDOWN, "sandbox", True, reason="t", actor="operator")
    t0 = time.monotonic()
    blocked = False
    while time.monotonic() - t0 < MAX_PROPAGATION_S:
        resp = kernel.invoke(api_key=KEY, tool_name="search_partners", args={"query": "x"})
        if not resp["ok"] and resp["error"]["code"] == "KILL_SWITCH_ACTIVE":
            blocked = True
            break
        time.sleep(0.1)
    assert blocked, "FULL_SHUTDOWN khong chan tier-0 <=5s"

    # 4) Tat flag -> phuc hoi <=5s (khong restart).
    flag_writer.set_flag(FULL_SHUTDOWN, "sandbox", False, reason="t", actor="operator")
    flag_writer.set_flag("TOOL_DISABLE:create_draft_crm_lead", "sandbox", False, reason="t", actor="operator")
    t0 = time.monotonic()
    recovered = False
    last_resp: dict | None = None
    while time.monotonic() - t0 < MAX_PROPAGATION_S:
        last_resp = _invoke(kernel)
        if last_resp["ok"] is True:
            recovered = True
            break
        time.sleep(0.1)
    assert recovered, f"kernel khong phuc hoi <=5s sau khi tat flag: {last_resp}"

    # 5) audit_logs ghi KILL_SWITCH_BLOCKED.
    with psycopg.connect(DB_URL) as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM audit_logs WHERE policy_decision='KILL_SWITCH_BLOCKED'")
        (n,) = cur.fetchone()
    assert n >= 3
