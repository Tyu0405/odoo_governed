"""Unit test FR-DOC-04: math check + warning flags."""

from __future__ import annotations

from odoo_governed.extract.mathcheck import check_bill_math, tolerance_for
from odoo_governed.extract.schemas import VendorBillExtraction


def _bill(**over) -> VendorBillExtraction:
    base = {
        "invoice_ref": "INV-1",
        "invoice_date": "2026-12-01",
        "currency": "USD",
        "lines": [
            {"description": "a", "quantity": 2, "unit_price": 10.0, "tax_rate": 0.1, "line_subtotal": 20.0}
        ],
        "subtotal": 20.0,
        "tax_total": 2.0,
        "grand_total": 22.0,
        "field_confidence": {},
    }
    base.update(over)
    return VendorBillExtraction.model_validate(base)


def test_clean_bill_no_flags() -> None:
    assert check_bill_math(_bill()) == []


def test_amount_mismatch_lines_vs_subtotal() -> None:
    bill = _bill(subtotal=25.0)
    assert "AMOUNT_MISMATCH" in check_bill_math(bill)


def test_amount_mismatch_grand_total() -> None:
    bill = _bill(grand_total=25.0)
    assert "AMOUNT_MISMATCH" in check_bill_math(bill)


def test_vnd_tolerance_100() -> None:
    assert tolerance_for("VND") == 100.0
    bill = _bill(
        currency="VND",
        subtotal=20_000_050,
        lines=[
            {
                "description": "a",
                "quantity": 1,
                "unit_price": 20_000_000,
                "tax_rate": 0,
                "line_subtotal": 20_000_000,
            }
        ],
        tax_total=0,
        grand_total=20_000_050,
    )
    # lech 50 VND < dung sai 100 VND -> khong flag
    assert "AMOUNT_MISMATCH" not in check_bill_math(bill)


def test_high_value_review_flag() -> None:
    bill = _bill(grand_total=9999.0, subtotal=9999.0, tax_total=0.0)
    flags = check_bill_math(bill, high_value_threshold=5000)
    assert "HIGH_VALUE_REVIEW" in flags


def test_low_confidence_flag() -> None:
    bill = _bill(field_confidence={"grand_total": 0.5, "subtotal": 0.9})
    assert "LOW_CONFIDENCE" in check_bill_math(bill)


def test_seed_mismatch_invoice_flagged() -> None:
    """Fixture invoice_amount_mismatch.json trong seed_data bi gan co."""
    import json
    from pathlib import Path

    raw = json.loads(
        (Path(__file__).parents[2] / "sandbox/seed_data/documents/invoice_amount_mismatch.json").read_text(
            "utf-8"
        )
    )
    flags = check_bill_math(VendorBillExtraction.model_validate(raw))
    assert "AMOUNT_MISMATCH" in flags
