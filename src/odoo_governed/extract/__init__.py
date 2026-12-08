"""Document extraction: schema strict, math check, anti-injection, Extractor interface."""

from odoo_governed.extract.extractor import Extractor, FakeExtractor, compute_idempotency_key
from odoo_governed.extract.injection import InjectionScanner, wrap_untrusted
from odoo_governed.extract.mathcheck import check_bill_math
from odoo_governed.extract.schemas import (
    RfqExtraction,
    RfqRequestedItem,
    VendorBillExtraction,
    VendorBillLine,
)

__all__ = [
    "Extractor",
    "FakeExtractor",
    "InjectionScanner",
    "RfqExtraction",
    "RfqRequestedItem",
    "VendorBillExtraction",
    "VendorBillLine",
    "check_bill_math",
    "compute_idempotency_key",
    "wrap_untrusted",
]
