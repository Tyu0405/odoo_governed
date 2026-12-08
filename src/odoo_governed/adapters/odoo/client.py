"""OdooAdapter: cac thao tac nghiep vu read-only + draft-only tren Odoo.

Phase 0: khung + interface day du, phan goi Odoo that la stub/TODO ro rang.
Moi ham di qua allowlist cung truoc khi cham transport - KHONG co
ham generic execute_kw nao ton tai.
"""

from __future__ import annotations

from typing import Any

from odoo_governed.adapters.odoo.allowlist import assert_read_allowed, assert_write_allowed
from odoo_governed.adapters.odoo.transport import OdooTransport
from odoo_governed.errors import ErrorCode, GovernedError

# Cac truong toi gian tra ve cho tung model (field allowlist)
PARTNER_FIELDS = ["id", "name", "vat", "email", "phone", "is_company"]
PRODUCT_FIELDS = [
    "id",
    "default_code",
    "name",
    "list_price",
    "standard_price",
    "uom_id",
    "qty_available",
]
SALE_ORDER_FIELDS = [
    "id",
    "name",
    "partner_id",
    "state",
    "amount_total",
    "date_order",
    "order_line",
]
VENDOR_BILL_FIELDS = [
    "id",
    "name",
    "ref",
    "partner_id",
    "state",
    "invoice_date",
    "amount_total",
    "move_type",
]
CRM_LEAD_FIELDS = [
    "id",
    "name",
    "partner_id",
    "contact_name",
    "email_from",
    "phone",
    "tag_ids",
    "description",
]


class FakeOdooTransport:
    """Transport gia lap cho test/sandbox: tra du lieu fixture, khong goi mang.

    Phase 0 chua noi Odoo that - dung class nay de unit test adapter
    va chay demo sandbox khong can ERP.
    """

    def __init__(self, fixtures: dict[str, Any] | None = None, *, db: str = "odoo_sandbox") -> None:
        self._fixtures = fixtures or {}
        self._db = db
        self.calls: list[tuple[str, str]] = []
        self.created: list[tuple[str, dict[str, Any]]] = []

    def db_name(self) -> str:
        return self._db

    def call(
        self,
        model: str,
        method: str,
        *,
        args: list[Any] | None = None,
        kwargs: dict[str, Any] | None = None,
    ) -> Any:
        self.calls.append((model, method))
        key = f"{model}.{method}"
        if method == "create":
            vals = (args or [{}])[0] if args else (kwargs or {}).get("vals_list", [{}])[0]
            self.created.append((model, dict(vals)))
            return [len(self.created)]
        return self._fixtures.get(key, self._fixtures.get(model, []))


class OdooAdapter:
    """Business adapter tren OdooTransport. Chi cho phep thao tac allowlist."""

    def __init__(self, transport: OdooTransport) -> None:
        self._t = transport

    # ---------- env handshake ----------

    def get_governed_env(self) -> str | None:
        """Doc ir.config_parameter key `governed.env` (FR-ENV-01)."""
        assert_read_allowed("ir.config_parameter")
        rows = self._t.call(
            "ir.config_parameter",
            "search_read",
            kwargs={"domain": [["key", "=", "governed.env"]], "fields": ["value"], "limit": 1},
        )
        if not rows:
            return None
        return str(rows[0].get("value") or "")

    def db_name(self) -> str:
        return self._t.db_name()

    # ---------- Tier 0 read-only ----------

    def _search_read(
        self,
        model: str,
        domain: list[Any],
        fields: list[str],
        *,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        assert_read_allowed(model, "search_read")
        result = self._t.call(
            model, "search_read", kwargs={"domain": domain, "fields": fields, "limit": limit}
        )
        return list(result or [])

    def search_partners(self, query: str, *, limit: int = 20) -> list[dict[str, Any]]:
        domain = [["name", "ilike", query]]
        return self._search_read("res.partner", domain, PARTNER_FIELDS, limit=limit)

    def search_products(self, query: str, *, limit: int = 20) -> list[dict[str, Any]]:
        domain: list[Any] = ["|", ["name", "ilike", query], ["default_code", "ilike", query]]
        return self._search_read("product.product", domain, PRODUCT_FIELDS, limit=limit)

    def get_sale_orders(self, domain: list[Any], *, limit: int = 20) -> list[dict[str, Any]]:
        return self._search_read("sale.order", domain, SALE_ORDER_FIELDS, limit=limit)

    def get_vendor_bills(self, domain: list[Any], *, limit: int = 20) -> list[dict[str, Any]]:
        base: list[Any] = [["move_type", "=", "in_invoice"]]
        return self._search_read("account.move", base + domain, VENDOR_BILL_FIELDS, limit=limit)

    def get_crm_leads(self, domain: list[Any], *, limit: int = 20) -> list[dict[str, Any]]:
        return self._search_read("crm.lead", domain, CRM_LEAD_FIELDS, limit=limit)

    def find_duplicate_bill(
        self, partner_id: int, invoice_ref: str, invoice_date: str, amount_total: float
    ) -> list[dict[str, Any]]:
        """FR-DOC-05b: tim hoa don trung (partner, ref) hoac (partner, date, total)."""
        domain: list[Any] = [
            ["move_type", "=", "in_invoice"],
            ["partner_id", "=", partner_id],
            "|",
            ["ref", "=", invoice_ref],
            "&",
            ["invoice_date", "=", invoice_date],
            ["amount_total", "=", amount_total],
        ]
        return self._search_read("account.move", domain, VENDOR_BILL_FIELDS, limit=5)

    # ---------- Tier 1 draft-only write ----------

    def _create(self, model: str, values: dict[str, Any]) -> int:
        assert_write_allowed(model, "create", values)
        ids = self._t.call(model, "create", args=[values])
        return int(ids[0] if isinstance(ids, list) else ids)

    def create_draft_vendor_bill(self, values: dict[str, Any]) -> int:
        """Tao account.move in_invoice draft (state/move_type set cung)."""
        payload = dict(values)
        payload.pop("state", None)
        payload.pop("move_type", None)
        payload["move_type"] = "in_invoice"
        return self._create("account.move", payload)

    def create_draft_crm_lead(self, values: dict[str, Any]) -> int:
        return self._create("crm.lead", values)

    def create_draft_quotation(self, values: dict[str, Any]) -> int:
        payload = dict(values)
        payload.pop("state", None)
        return self._create("sale.order", payload)

    def create_attachment(self, values: dict[str, Any]) -> int:
        return self._create("ir.attachment", values)

    def post_internal_note(self, model: str, record_id: int, body: str) -> int:
        """Ghi internal note mail.mt_note, partner_ids=[] - KHONG gui email."""
        values = {
            "model": model,
            "res_id": record_id,
            "body": body,
            "message_type": "comment",
            "subtype_xmlid": "mail.mt_note",
            "partner_ids": [],
        }
        return self._create("mail.message", values)

    def read_state(self, model: str, record_id: int) -> str:
        """Doc lai state cua ban ghi (post-write verification, FR-DOC-06)."""
        assert_read_allowed(model)
        rows = self._t.call(model, "read", kwargs={"ids": [record_id], "fields": ["state"]})
        if not rows:
            raise GovernedError(ErrorCode.ODOO_UNAVAILABLE, f"Khong doc duoc {model}#{record_id}")
        return str(rows[0].get("state", ""))
