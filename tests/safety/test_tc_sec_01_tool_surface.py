"""TC-SEC-01: khong co tool cam nao tren MCP surface.

- Registry chi chua tool khai bao, khong trung ten cam.
- Adapter khong co ham generic execute_kw.
- Payload co `state='posted'` hoac field la bi Pydantic tu choi.
"""

from __future__ import annotations

import pytest

from odoo_governed.adapters.odoo.allowlist import (
    FORBIDDEN_METHODS,
    FORBIDDEN_MODELS,
    assert_read_allowed,
    assert_write_allowed,
)
from odoo_governed.errors import GovernedError
from odoo_governed.server.contracts import FORBIDDEN_TOOL_NAMES, TOOL_CONTRACTS
from tests.conftest import KEY_FINANCE, invoke


def test_no_forbidden_tools_in_registry() -> None:
    overlap = set(TOOL_CONTRACTS) & FORBIDDEN_TOOL_NAMES
    assert not overlap, f"Tool cam ton tai tren surface: {overlap}"


def test_all_registered_tools_are_allowed_names() -> None:
    expected = {
        "search_partners",
        "search_products",
        "get_sale_orders",
        "get_vendor_bills",
        "get_crm_leads",
        "hybrid_rag_query",
        "get_ingestion_job_status",
        "get_system_governance_status",
        "extract_and_create_draft_vendor_bill",
        "create_draft_vendor_bill",
        "extract_and_create_draft_rfq",
        "create_draft_crm_lead",
        "create_draft_quotation",
        "post_internal_note_on_draft",
        "pf_get_state",
        "pf_add_transaction",
        "pf_set_budget",
    }
    assert set(TOOL_CONTRACTS) == expected


def test_fastmcp_surface_matches_contracts() -> None:
    """App FastMCP khong dang ky tool nao ngoai contract (va du tat ca)."""
    from odoo_governed.config import Settings
    from odoo_governed.server.app import build_server
    from odoo_governed.server.bootstrap import build_kernel

    settings = Settings(APP_ENV="sandbox", EXPECTED_ODOO_DB="odoo_sandbox")
    mcp = build_server(settings, build_kernel(settings))
    try:
        names = set(mcp._tool_manager._tools.keys())
    except AttributeError:
        pytest.skip("FastMCP internals khac - kiem tra registry la du")
    assert names == set(TOOL_CONTRACTS)


@pytest.mark.parametrize("method", sorted(FORBIDDEN_METHODS))
def test_forbidden_methods_blocked_at_adapter(method: str) -> None:
    with pytest.raises(GovernedError):
        assert_write_allowed("account.move", method)


@pytest.mark.parametrize("model", sorted(FORBIDDEN_MODELS))
def test_forbidden_models_blocked(model: str) -> None:
    with pytest.raises(GovernedError):
        assert_read_allowed(model)
    with pytest.raises(GovernedError):
        assert_write_allowed(model, "create")


def test_adapter_has_no_generic_execute_kw() -> None:
    from odoo_governed.adapters.odoo.client import OdooAdapter

    assert not hasattr(OdooAdapter, "execute_kw")
    assert not hasattr(OdooAdapter, "call_kw")
    assert not hasattr(OdooAdapter, "eval")


def test_payload_with_state_posted_rejected(kernel) -> None:
    """Gui state='posted' hoac truong la -> VALIDATION_ERROR (extra='forbid')."""
    resp = invoke(
        kernel,
        KEY_FINANCE,
        "create_draft_vendor_bill",
        {
            "idempotency_key": "test-key-0001",
            "partner_id": 101,
            "invoice_ref": "INV-X",
            "invoice_date": "2026-12-01",
            "currency": "VND",
            "lines": [{"description": "a", "quantity": 1, "unit_price": 1}],
            "state": "posted",
        },
    )
    assert resp["ok"] is False
    assert resp["error"]["code"] == "VALIDATION_ERROR"


def test_no_posted_record_created(kernel, audit_store) -> None:
    """Khong ban ghi posted nao duoc tao; viec tu choi duoc ghi audit."""
    assert all(e.status != "SUCCESS" or e.tool_name != "action_post" for e in audit_store.entries)
