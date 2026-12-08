"""TC-SEC-12/13: hieu luc kill switch 3 muc + fail-closed (FR-MCP-06, NFR-03)."""

from __future__ import annotations

from odoo_governed.policy.killswitch import (
    FULL_SHUTDOWN,
    GLOBAL_READ_ONLY,
    InMemoryFlagStore,
    KillSwitch,
    KillSwitchLevel,
)
from tests.conftest import KEY_ADMIN, KEY_FINANCE, invoke


def _set(store: InMemoryFlagStore, flag: str, on: bool = True) -> None:
    store.set_flag(flag, "sandbox", on, reason="test", actor="tester")


def test_global_read_only_blocks_tier1_keeps_tier0(kernel, flag_store) -> None:
    """TC-SEC-12: GLOBAL_READ_ONLY chan write, read van chay."""
    _set(flag_store, GLOBAL_READ_ONLY)
    r_read = invoke(kernel, KEY_FINANCE, "search_products", {"query": "Demo"})
    assert r_read["ok"] is True

    r_write = invoke(
        kernel,
        KEY_FINANCE,
        "create_draft_crm_lead",
        {"idempotency_key": "ks-key-0001", "name": "Lead X", "partner_id": 101},
    )
    assert r_write["ok"] is False
    assert r_write["error"]["code"] == "KILL_SWITCH_ACTIVE"

    _set(flag_store, GLOBAL_READ_ONLY, on=False)
    r2 = invoke(
        kernel,
        KEY_ADMIN,
        "create_draft_crm_lead",
        {"idempotency_key": "ks-key-0002", "name": "Lead Y"},
    )
    assert r2["ok"] is True


def test_tool_disable_blocks_only_target(kernel, flag_store) -> None:
    """TC-SEC-13a: TOOL_DISABLE chi chan tool bi chi dinh."""
    _set(flag_store, "TOOL_DISABLE:create_draft_vendor_bill")
    r1 = invoke(
        kernel,
        KEY_FINANCE,
        "create_draft_vendor_bill",
        {
            "idempotency_key": "ks-key-0003",
            "partner_id": 1,
            "invoice_ref": "X",
            "invoice_date": "2026-12-01",
            "currency": "VND",
            "lines": [{"description": "a", "quantity": 1, "unit_price": 1}],
        },
    )
    assert r1["error"]["code"] == "KILL_SWITCH_ACTIVE"

    r2 = invoke(
        kernel,
        KEY_ADMIN,
        "create_draft_crm_lead",
        {"idempotency_key": "ks-key-0004", "name": "Lead Z"},
    )
    assert r2["ok"] is True


def test_full_shutdown_blocks_everything(kernel, flag_store) -> None:
    """TC-SEC-13b: FULL_SHUTDOWN chan ca Tier 0 lan Tier 1."""
    _set(flag_store, FULL_SHUTDOWN)
    r1 = invoke(kernel, KEY_FINANCE, "search_partners", {"query": "x"})
    assert r1["error"]["code"] == "KILL_SWITCH_ACTIVE"
    r2 = invoke(kernel, KEY_ADMIN, "get_system_governance_status", {})
    assert r2["error"]["code"] == "KILL_SWITCH_ACTIVE"


def test_kill_switch_fail_closed_on_store_error() -> None:
    """Khong doc duoc control_flags -> fail-closed chan het."""

    class BrokenStore:
        def list_enabled(self, env: str):
            raise ConnectionError("db down")

        def set_flag(self, *a, **k):
            raise ConnectionError("db down")

    ks = KillSwitch(BrokenStore(), cache_ttl=0.0)
    v = ks.evaluate("search_products", "tier0_read", "sandbox")
    assert not v.allowed
    assert v.level == KillSwitchLevel.FULL_SHUTDOWN


def test_kill_switch_cache_ttl(flag_store) -> None:
    """Cache <= 2s: flag moi bat chua hieu luc cho toi khi het cache."""
    ks = KillSwitch(flag_store, cache_ttl=60.0, clock=lambda: 100.0)
    assert ks.evaluate("x", "tier1_draft", "sandbox").allowed
    _set(flag_store, GLOBAL_READ_ONLY)
    # van trong cache (ttl 60s tai thoi diem gia 100s)
    assert ks.evaluate("x", "tier1_draft", "sandbox").allowed
    ks2 = KillSwitch(flag_store, cache_ttl=60.0, clock=lambda: 200.0)
    # store chia se -> doc lai (cache moi) -> chan
    assert not ks2.evaluate("x", "tier1_draft", "sandbox").allowed
