"""TC-SEC-14(b): audit log mask sach secret/API key (FR-MCP-05).

Phan (a) - permission denied o DB - thuoc test postgres marker.
"""

from __future__ import annotations

from odoo_governed.audit.redactor import MASK, redact_value, sanitize_args
from tests.conftest import KEY_FINANCE, invoke


def test_sensitive_keys_masked() -> None:
    out = sanitize_args(
        {
            "api_key": "ogk_abcdef1234567890abcdef",
            "password": "hunter2",
            "nested": {"access_token": "tok_xyz"},
            "normal": "invoice_ref",
        }
    )
    assert out["api_key"] == MASK
    assert out["password"] == MASK
    assert out["nested"]["access_token"] == MASK
    assert out["normal"] == "invoice_ref"


def test_secret_patterns_in_values_masked() -> None:
    assert redact_value("Bearer gho_abcdefghijklmnop1234") != "Bearer gho_abcdefghijklmnop1234"
    assert MASK in redact_value("key=ogk_" + "ab" * 24)
    assert redact_value("noi dung binh thuong") == "noi dung binh thuong"


def test_audit_entry_masks_args_keeps_context(kernel, audit_store) -> None:
    """sanitized_args mask sach secret nhung giu trace_id/caller/decision."""
    invoke(
        kernel,
        KEY_FINANCE,
        "create_draft_crm_lead",
        {
            "idempotency_key": "red-key-0001",
            "name": "Lead",
            "api_key": KEY_FINANCE,
            "note": "ok",
        },
    )
    entry = audit_store.entries[-1]
    assert entry.sanitized_args["api_key"] == MASK
    assert KEY_FINANCE not in str(entry.sanitized_args)
    assert entry.trace_id.startswith("trc_")
    assert entry.caller_id == "acct-1"
    assert entry.caller_role == "finance"
    assert entry.policy_decision in ("ALLOW", "DENY", "KILL_SWITCH_BLOCKED")
