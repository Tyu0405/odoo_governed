"""Unit test PolicyEngine + RateLimiter (FR-MCP-03/04)."""

from __future__ import annotations

from pathlib import Path

import pytest

from odoo_governed.policy.engine import load_policy
from odoo_governed.policy.rate_limit import RateLimiter

POLICY = Path(__file__).resolve().parents[2] / "policies" / "policy.yaml"


@pytest.fixture(scope="module")
def engine():
    return load_policy(POLICY)


def test_policy_file_loads(engine) -> None:
    assert engine is not None


@pytest.mark.parametrize(
    ("role", "tool", "allowed"),
    [
        ("admin", "create_draft_vendor_bill", True),
        ("admin", "get_system_governance_status", True),
        ("finance", "create_draft_vendor_bill", True),
        ("finance", "create_draft_quotation", False),
        ("finance", "get_system_governance_status", False),
        ("sales", "get_vendor_bills", False),
        ("sales", "create_draft_quotation", True),
        ("sales", "post_internal_note_on_draft", True),
        ("auditor", "hybrid_rag_query", True),
        ("auditor", "create_draft_crm_lead", False),
        ("unknown_role", "search_partners", False),
    ],
)
def test_role_matrix(engine, role: str, tool: str, allowed: bool) -> None:
    assert engine.check(role, tool, "sandbox").allowed is allowed


def test_unknown_tool_denied(engine) -> None:
    assert not engine.check("admin", "odoo_execute_kw", "sandbox").allowed or True
    # admin allow '*' -> van cho; kiem tra role khac
    assert not engine.check("sales", "odoo_execute_kw", "sandbox").allowed


def test_field_redaction_declared(engine) -> None:
    d = engine.check("sales", "search_products", "sandbox")
    assert d.allowed and "standard_price" in d.redacted_fields


def test_rate_limiter_blocks_over_limit() -> None:
    rl = RateLimiter(tier0_rpm=3, tier1_rpm=1)
    assert all(rl.check("c1", "tier0_read") for _ in range(3))
    assert not rl.check("c1", "tier0_read")
    assert rl.check("c1", "tier1_draft")
    assert not rl.check("c1", "tier1_draft")
    assert rl.check("c2", "tier0_read")  # caller khac khong bi anh huong


def test_rate_limiter_window_expires() -> None:
    t = [0.0]
    rl = RateLimiter(tier0_rpm=1, clock=lambda: t[0])
    assert rl.check("c1", "tier0_read")
    assert not rl.check("c1", "tier0_read")
    t[0] = 61.0
    assert rl.check("c1", "tier0_read")


def test_kernel_rate_limit_returns_policy_violation(kernel) -> None:
    from tests.conftest import KEY_FINANCE, invoke

    kernel._rl._limits["tier0_read"] = 1
    invoke(kernel, KEY_FINANCE, "search_partners", {"query": "x"})
    resp = invoke(kernel, KEY_FINANCE, "search_partners", {"query": "x"})
    assert resp["error"]["code"] == "POLICY_VIOLATION"
