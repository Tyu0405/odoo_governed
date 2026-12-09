"""Fixture Odoo mo phong 'that' tu sandbox/seed_data cho test TC-FUNC-*.

Dung `FakeOdooTransport(filter_domains=True)`: domain evaluator mini lam cho
doi chieu partner/product + duplicate-check chay nhu Odoo that, thay vi tra
nguyen fixture nhu che do mac dinh.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from odoo_governed.adapters.odoo.client import FakeOdooTransport

SEED_DIR = Path(__file__).resolve().parents[1] / "sandbox" / "seed_data"
DOC_DIR = SEED_DIR / "documents"
MANIFEST_PATH = SEED_DIR / "manifest.json"

AI_DRAFT_TAG_ID = 42
CURRENCY_VND_ID = 33
CURRENCY_USD_ID = 1

# Bill da ton tai tren Odoo - dung cho kich ban hoa don trung (trung
# ref/partner/invoice_date/amount_total voi invoice_clean|duplicate.json).
EXISTING_BILL: dict[str, Any] = {
    "id": 55501,
    "name": "BILL/2026/00001",
    "ref": "INV-DEMO-0001",
    "partner_id": [101, "NCC Demo Sao Mai"],
    "move_type": "in_invoice",
    "invoice_date": "2026-12-01",
    "amount_total": 33000000,
    "state": "draft",
}


def _partner_rows() -> list[dict[str, Any]]:
    partners = json.loads((SEED_DIR / "partners.json").read_text(encoding="utf-8"))
    return [
        {
            "id": p["id"],
            "name": p["name"],
            "vat": p.get("vat"),
            "email": p.get("email"),
            "phone": p.get("phone"),
            "is_company": bool(p.get("is_company", True)),
            "customer_rank": 1 if p.get("partner_type") == "customer" else 0,
            "supplier_rank": 1 if p.get("partner_type") == "supplier" else 0,
        }
        for p in partners
    ]


def _product_rows() -> list[dict[str, Any]]:
    products = json.loads((SEED_DIR / "products.json").read_text(encoding="utf-8"))
    return [
        {
            "id": p["id"],
            "default_code": p["default_code"],
            "name": p["name"],
            "list_price": p["list_price"],
            "standard_price": p["standard_price"],
            "qty_available": p.get("qty_available", 0),
            "uom_id": [1, "Units"],
        }
        for p in products
    ]


def seed_odoo_transport(*, existing_bills: list[dict[str, Any]] | None = None) -> FakeOdooTransport:
    """Transport gia co loc domain, du lieu = 12 partner + 24 product seed."""
    return FakeOdooTransport(
        {
            "ir.config_parameter": [{"key": "governed.env", "value": "sandbox"}],
            "res.partner": _partner_rows(),
            "product.product": _product_rows(),
            "res.currency": [
                {"id": CURRENCY_VND_ID, "name": "VND"},
                {"id": CURRENCY_USD_ID, "name": "USD"},
            ],
            "crm.tag": [{"id": AI_DRAFT_TAG_ID, "name": "ai-draft"}],
            "crm.lead": [],
            "account.move": list(existing_bills or []),
            "sale.order": [],
            "ir.attachment": [],
        },
        db="odoo_sandbox",
        filter_domains=True,
    )


def load_manifest(kind: str) -> list[dict[str, Any]]:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    return [d for d in manifest["documents"] if d.get("kind") == kind]
