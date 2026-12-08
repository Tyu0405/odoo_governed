"""Schema Pydantic v2 strict cho boc tach chung tu (FR-DOC-03, FR-DOC-07).

`extra='forbid'`: tu choi truong la - chong prompt injection them payload.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VendorBillLine(_Strict):
    """Mot dong hang tren hoa don."""

    description: str = Field(min_length=1, max_length=2000)
    quantity: float = Field(gt=0)
    unit_price: float = Field(ge=0)
    tax_rate: float = Field(default=0.0, ge=0, le=1.0)
    line_subtotal: float = Field(ge=0)


class VendorBillExtraction(_Strict):
    """Ket qua boc tach Vendor Bill (FR-DOC-03)."""

    vendor_name: str | None = Field(default=None, max_length=500)
    vendor_vat: str | None = Field(default=None, max_length=64)
    vendor_email: str | None = Field(default=None, max_length=320)
    invoice_ref: str = Field(min_length=1, max_length=128)
    invoice_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    due_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    currency: str = Field(min_length=3, max_length=3)
    lines: list[VendorBillLine] = Field(min_length=1, max_length=500)
    subtotal: float = Field(ge=0)
    tax_total: float = Field(default=0.0, ge=0)
    grand_total: float = Field(ge=0)
    field_confidence: dict[str, float] = Field(default_factory=dict)

    @field_validator("currency")
    @classmethod
    def _currency_iso(cls, v: str) -> str:
        if not _CURRENCY_RE.match(v):
            raise ValueError("currency phai la ma ISO-4217 (vd USD, VND, EUR)")
        return v

    @field_validator("field_confidence")
    @classmethod
    def _confidence_range(cls, v: dict[str, float]) -> dict[str, float]:
        for k, c in v.items():
            if not 0.0 <= c <= 1.0:
                raise ValueError(f"field_confidence['{k}'] phai trong [0,1]")
        return v


class RfqRequestedItem(_Strict):
    """Mot mat hang khach yeu cau bao gia."""

    sku_or_name: str = Field(min_length=1, max_length=500)
    quantity: float = Field(gt=0)
    notes: str | None = Field(default=None, max_length=2000)


class RfqExtraction(_Strict):
    """Ket qua boc tach Lead/RFQ (FR-DOC-07)."""

    company_name: str | None = Field(default=None, max_length=500)
    contact_name: str | None = Field(default=None, max_length=500)
    email: str | None = Field(default=None, max_length=320)
    phone: str | None = Field(default=None, max_length=64)
    summary: str = Field(default="", max_length=5000)
    requested_items: list[RfqRequestedItem] = Field(default_factory=list, max_length=200)
    requested_delivery_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    budget: float | None = Field(default=None, ge=0)
    field_confidence: dict[str, float] = Field(default_factory=dict)


# Canh bao chuan (FR-DOC-04/05/08)
WarningFlag = Literal[
    "AMOUNT_MISMATCH",
    "HIGH_VALUE_REVIEW",
    "LOW_CONFIDENCE",
    "VENDOR_UNMATCHED",
    "POSSIBLE_DUPLICATE",
    "NEEDS_ACCOUNT_REVIEW",
    "PRODUCT_UNMATCHED",
    "INJECTION_SUSPECTED",
]
