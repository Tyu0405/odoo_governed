"""Unit test: Pydantic strict schemas + luong draft-only + note guard."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from odoo_governed.extract.schemas import VendorBillExtraction
from tests.conftest import KEY_FINANCE, KEY_SALES, invoke


def test_schema_rejects_extra_field() -> None:
    """extra='forbid': truong la (vd injection them `state`) bi tu choi."""
    with pytest.raises(ValidationError):
        VendorBillExtraction.model_validate(
            {
                "invoice_ref": "X",
                "invoice_date": "2026-12-01",
                "currency": "USD",
                "lines": [{"description": "a", "quantity": 1, "unit_price": 1, "line_subtotal": 1}],
                "subtotal": 1,
                "tax_total": 0,
                "grand_total": 1,
                "state": "posted",
            }
        )


def test_schema_rejects_bad_currency() -> None:
    with pytest.raises(ValidationError):
        VendorBillExtraction.model_validate(
            {
                "invoice_ref": "X",
                "invoice_date": "2026-12-01",
                "currency": "US1",
                "lines": [{"description": "a", "quantity": 1, "unit_price": 1, "line_subtotal": 1}],
                "subtotal": 1,
                "tax_total": 0,
                "grand_total": 1,
            }
        )


def test_extract_and_create_draft_bill_happy_path(kernel, bill_b64, job_store) -> None:
    """Luong day du: boc tach -> draft + attachment + note + job COMPLETED."""
    resp = invoke(
        kernel,
        KEY_FINANCE,
        "extract_and_create_draft_vendor_bill",
        {
            "idempotency_key": "flow-key-01",
            "file_base64": bill_b64,
            "filename": "bill.json",
            "source_channel": "api_upload",
        },
    )
    assert resp["ok"] is True, resp
    assert resp["env"] == "sandbox"
    assert resp["trace_id"].startswith("trc_")
    job = job_store.get_by_idempotency_key("sandbox", "flow-key-01")
    assert job and job.status == "COMPLETED" and job.odoo_model == "account.move"


def test_dry_run_creates_nothing(kernel, bill_b64, odoo_transport, job_store) -> None:
    """Tier 1 dry_run chi preview, khong ghi Odoo."""
    resp = invoke(
        kernel,
        KEY_FINANCE,
        "extract_and_create_draft_vendor_bill",
        {
            "idempotency_key": "dry-key-01",
            "file_base64": bill_b64,
            "filename": "bill.json",
            "source_channel": "api_upload",
            "dry_run": True,
        },
    )
    assert resp["ok"] is True and resp["data"]["dry_run"] is True
    assert not odoo_transport.created
    job = job_store.get_by_idempotency_key("sandbox", "dry-key-01")
    assert job is None or job.status != "COMPLETED"


def test_vendor_unmatched_goes_triage(kernel_factory, bill_fixture) -> None:
    """FR-DOC-05: khong khop NCC -> NEEDS_TRIAGE, khong tu tao partner."""
    import base64

    from odoo_governed.adapters.odoo.client import FakeOdooTransport

    transport = FakeOdooTransport(
        {
            "ir.config_parameter": [{"value": "sandbox"}],
            "res.partner": [{"id": 1, "name": "A"}, {"id": 2, "name": "B"}],
        }
    )
    kernel = kernel_factory(transport)
    b64 = base64.b64encode(bill_fixture).decode()
    resp = invoke(
        kernel,
        KEY_FINANCE,
        "extract_and_create_draft_vendor_bill",
        {
            "idempotency_key": "triage-key-1",
            "file_base64": b64,
            "filename": "b.json",
            "source_channel": "api_upload",
        },
    )
    assert resp["ok"] is False
    assert resp["error"]["code"] == "NEEDS_TRIAGE"
    assert "VENDOR_UNMATCHED" in resp["data"]["warnings"]
    assert not transport.created  # khong tao res.partner bia


def test_post_note_blocked_on_non_draft(kernel) -> None:
    """post_internal_note_on_draft tu choi ban ghi khong phai draft."""
    resp = invoke(
        kernel,
        KEY_SALES,
        "post_internal_note_on_draft",
        {"model": "sale.order", "record_id": 1, "body_text": "x"},
    )
    assert resp["ok"] is False
    assert resp["error"]["code"] == "POLICY_VIOLATION"


def test_post_note_allowed_on_draft(kernel) -> None:
    resp = invoke(
        kernel,
        KEY_FINANCE,
        "post_internal_note_on_draft",
        {"model": "account.move", "record_id": 1, "body_text": "noi dung note"},
    )
    assert resp["ok"] is True
    assert resp["data"]["note_id"] > 0
