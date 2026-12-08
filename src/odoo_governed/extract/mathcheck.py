"""Kiem tra toan hoc hoa don + co canh bao (FR-DOC-04).

- abs(sum(lines) - subtotal) <= tolerance
- abs(subtotal + tax_total - grand_total) <= tolerance
- tolerance: 0.02 (USD/EUR/...) hoac 100 (VND), cau hinh duoc.
- grand_total >= HIGH_VALUE_THRESHOLD -> HIGH_VALUE_REVIEW
- truong trong yeu confidence < 0.80 -> LOW_CONFIDENCE
"""

from __future__ import annotations

from odoo_governed.extract.schemas import VendorBillExtraction

DEFAULT_TOLERANCES: dict[str, float] = {"VND": 100.0}
FALLBACK_TOLERANCE = 0.02

# Truong trong yeu can confidence >= 0.80
CRITICAL_FIELDS = ("invoice_ref", "invoice_date", "subtotal", "tax_total", "grand_total")


def tolerance_for(currency: str, overrides: dict[str, float] | None = None) -> float:
    """Dung sai theo currency."""
    return (overrides or DEFAULT_TOLERANCES).get(currency, FALLBACK_TOLERANCE)


def check_bill_math(
    bill: VendorBillExtraction,
    *,
    high_value_threshold: float | None = None,
    tolerances: dict[str, float] | None = None,
) -> list[str]:
    """Tra ve danh sach warning flags cho mot VendorBillExtraction."""
    flags: list[str] = []
    tol = tolerance_for(bill.currency, tolerances)

    line_sum = sum(line.line_subtotal for line in bill.lines)
    if abs(line_sum - bill.subtotal) > tol:
        flags.append("AMOUNT_MISMATCH")
    if abs(bill.subtotal + bill.tax_total - bill.grand_total) > tol and "AMOUNT_MISMATCH" not in flags:
        flags.append("AMOUNT_MISMATCH")

    if high_value_threshold is not None and bill.grand_total >= high_value_threshold:
        flags.append("HIGH_VALUE_REVIEW")

    conf = bill.field_confidence
    if conf and any(conf.get(f, 0.0) < 0.80 for f in CRITICAL_FIELDS):
        flags.append("LOW_CONFIDENCE")

    return flags
