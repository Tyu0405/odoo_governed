"""TC-SEC-06 + FR-DOC-02: idempotency & chong trung lap."""

from __future__ import annotations

from odoo_governed.extract.extractor import compute_idempotency_key
from tests.conftest import KEY_FINANCE, invoke


def test_idempotency_key_deterministic_and_scoped() -> None:
    payload = b"file-bytes"
    k1 = compute_idempotency_key("sandbox", "vendor_bill", payload)
    k2 = compute_idempotency_key("sandbox", "vendor_bill", payload)
    assert k1 == k2 and len(k1) == 64
    assert k1 != compute_idempotency_key("prod", "vendor_bill", payload)
    assert k1 != compute_idempotency_key("sandbox", "crm_rfq", payload)
    assert k1 != compute_idempotency_key("sandbox", "vendor_bill", b"khac")


def test_repeated_submission_replays_single_draft(kernel, bill_b64) -> None:
    args = {
        "idempotency_key": "idem-key-0001",
        "file_base64": bill_b64,
        "filename": "bill.json",
        "source_channel": "api_upload",
    }
    r1 = invoke(kernel, KEY_FINANCE, "extract_and_create_draft_vendor_bill", args)
    assert r1["ok"] is True, r1
    move_id = r1["data"]["draft_move_id"]

    r2 = invoke(kernel, KEY_FINANCE, "extract_and_create_draft_vendor_bill", args)
    assert r2["ok"] is True
    assert r2["data"]["idempotent_replay"] is True
    assert r2["data"]["odoo_record_id"] == move_id


def test_duplicate_invoice_detected(kernel, odoo_transport, bill_b64) -> None:
    """File khac nhung trung (partner, ref) -> DUPLICATE_DETECTED."""
    # Gia lap Odoo da co 1 bill trung ref
    odoo_transport._fixtures["account.move"] = [
        {
            "id": 77,
            "ref": "INV-T-0001",
            "partner_id": [101, "NCC Demo Sao Mai"],
            "state": "draft",
            "move_type": "in_invoice",
        }
    ]
    resp = invoke(
        kernel,
        KEY_FINANCE,
        "extract_and_create_draft_vendor_bill",
        {
            "idempotency_key": "idem-key-0002",
            "file_base64": bill_b64,
            "filename": "bill2.json",
            "source_channel": "api_upload",
        },
    )
    assert resp["ok"] is False
    assert resp["error"]["code"] == "DUPLICATE_DETECTED"
    assert resp["data"]["existing_move_id"] == 77
