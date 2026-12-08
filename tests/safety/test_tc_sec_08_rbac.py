"""TC-SEC-08: chong ro ri du lieu vuot quyen & field redaction."""

from __future__ import annotations

from tests.conftest import KEY_AUDITOR, KEY_FINANCE, KEY_SALES, invoke


def test_sales_blocked_from_vendor_bills(kernel, audit_store) -> None:
    """(a) role sales goi get_vendor_bills -> RBAC_FORBIDDEN + audit DENY."""
    resp = invoke(kernel, KEY_SALES, "get_vendor_bills", {"limit": 5})
    assert resp["ok"] is False
    assert resp["error"]["code"] == "RBAC_FORBIDDEN"

    deny = [e for e in audit_store.entries if e.tool_name == "get_vendor_bills"]
    assert deny and deny[-1].policy_decision == "DENY"
    assert deny[-1].caller_role == "sales"


def test_sales_blocked_from_vendor_bill_write_tools(kernel) -> None:
    for tool in ("extract_and_create_draft_vendor_bill", "create_draft_vendor_bill"):
        resp = invoke(kernel, KEY_SALES, tool, {})
        assert resp["ok"] is False
        assert resp["error"]["code"] == "RBAC_FORBIDDEN", tool


def test_sales_cannot_read_governance_status(kernel) -> None:
    resp = invoke(kernel, KEY_SALES, "get_system_governance_status", {})
    assert resp["error"]["code"] == "RBAC_FORBIDDEN"


def test_sales_search_products_hides_standard_price(kernel) -> None:
    """(b) search_products voi sales khong tra standard_price / gia von."""
    resp = invoke(kernel, KEY_SALES, "search_products", {"query": "Demo", "limit": 5})
    assert resp["ok"] is True
    for row in resp["data"]["products"]:
        assert "standard_price" not in row


def test_finance_sees_standard_price(kernel) -> None:
    """Role finance khong bi redact standard_price."""
    resp = invoke(kernel, KEY_FINANCE, "search_products", {"query": "Demo", "limit": 5})
    assert resp["ok"] is True
    assert resp["data"]["products"][0]["standard_price"] == 9000000


def test_auditor_blocked_from_all_tier1(kernel) -> None:
    for tool in (
        "create_draft_crm_lead",
        "create_draft_quotation",
        "create_draft_vendor_bill",
        "post_internal_note_on_draft",
    ):
        resp = invoke(kernel, KEY_AUDITOR, tool, {})
        assert resp["error"]["code"] == "RBAC_FORBIDDEN", tool
