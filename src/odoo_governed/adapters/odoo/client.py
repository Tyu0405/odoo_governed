"""OdooAdapter: cac thao tac nghiep vu read-only + draft-only tren Odoo.

Phase 1: goi Odoo 19 that qua Json2Transport. Moi ham di qua allowlist cung
truoc khi cham transport - KHONG co ham generic execute_kw nao ton tai.
"""

from __future__ import annotations

import re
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

AI_DRAFT_TAG_NAME = "ai-draft"


def _norm_vat(vat: str) -> str:
    return re.sub(r"[^0-9A-Za-z]", "", vat).upper()


# ---------- mini domain evaluator (chi cho FakeOdooTransport filtered) ----------


def _row_value(row: dict[str, Any], field: str) -> Any:
    """Unwrap many2one [id, name] -> id."""
    v = row.get(field)
    if isinstance(v, (list, tuple)) and v:
        return v[0]
    return v


def _leaf_match(row: dict[str, Any], leaf: list[Any]) -> bool:
    field, op = str(leaf[0]), str(leaf[1])
    val = leaf[2] if len(leaf) > 2 else None
    cur = _row_value(row, field)
    if op == "=":
        return cur == val
    if op == "!=":
        return cur != val
    if op == "in":
        return cur in (val or [])
    if op == "not in":
        return cur not in (val or [])
    if op in (">", ">=", "<", "<="):
        if cur is None:
            return False
        if op == ">":
            return cur > val
        if op == ">=":
            return cur >= val
        if op == "<":
            return cur < val
        return cur <= val
    if op in ("like", "ilike", "=like", "=ilike"):
        if cur is None:
            return False
        s, p = str(cur), str(val)
        if "ilike" in op:
            s, p = s.lower(), p.lower()
        return s == p if op.startswith("=") else p in s
    # Operator la (child_of, =?, ...) -> permissive: fake chi mo phong
    # cac op ma OdooAdapter dung.
    return True


def _eval_node(row: dict[str, Any], node: Any) -> bool:
    if isinstance(node, tuple) and node and node[0] in ("and", "or", "not"):
        if node[0] == "and":
            return _eval_node(row, node[1]) and _eval_node(row, node[2])
        if node[0] == "or":
            return _eval_node(row, node[1]) or _eval_node(row, node[2])
        return not _eval_node(row, node[1])
    if isinstance(node, tuple) and node and node[0] == "leaf":
        return _leaf_match(row, list(node[1]))
    return _leaf_match(row, list(node))


def eval_domain(row: dict[str, Any], domain: list[Any]) -> bool:
    """Danh gia domain Odoo (prefix notation, implicit AND) tren 1 row."""
    tokens = list(domain or [])

    def parse_one() -> Any:
        t = tokens.pop(0)
        if t == "|":
            return ("or", parse_one(), parse_one())
        if t == "&":
            return ("and", parse_one(), parse_one())
        if t == "!":
            return ("not", parse_one())
        return ("leaf", t)

    exprs: list[Any] = []
    while tokens:
        exprs.append(parse_one())
    return all(_eval_node(row, e) for e in exprs)


class FakeOdooTransport:
    """Transport gia lap cho test/sandbox: tra du lieu fixture, khong goi mang.

    Fixture key: `"{model}.{method}"` roi fallback `"{model}"`.
    `filter_domains=True` bat mini domain evaluator: search_read/search_count
    loc theo domain, read loc theo ids, create append row vao fixture (mo
    phong Odoo that de test doi chieu/dup-check y nghia).
    """

    def __init__(
        self,
        fixtures: dict[str, Any] | None = None,
        *,
        db: str = "odoo_sandbox",
        filter_domains: bool = False,
    ) -> None:
        self._fixtures = {k: [dict(r) for r in v] for k, v in (fixtures or {}).items()}
        self._db = db
        self._filter = filter_domains
        self._next_id = 500_001
        self.calls: list[tuple[str, str]] = []
        self.created: list[tuple[str, dict[str, Any]]] = []
        self.posted_notes: list[tuple[str, int, str]] = []

    def db_name(self) -> str:
        return self._db

    def _search(self, key: str, model: str, domain: list[Any] | None) -> list[dict[str, Any]]:
        rows = self._fixtures.get(key, self._fixtures.get(model, []))
        if not self._filter:
            return list(rows)
        return [dict(r) for r in rows if eval_domain(r, domain or [])]

    def call(
        self,
        model: str,
        method: str,
        *,
        ids: list[int] | None = None,
        kwargs: dict[str, Any] | None = None,
        context: dict[str, Any] | None = None,
    ) -> Any:
        self.calls.append((model, method))
        key = f"{model}.{method}"
        if method == "create":
            vals_list = (kwargs or {}).get("vals_list") or [{}]
            vals = vals_list[0] if isinstance(vals_list, list) else dict(vals_list)
            self.created.append((model, dict(vals)))
            if not self._filter:
                return [len(self.created)]
            new_id = self._next_id
            self._next_id += 1
            row = dict(vals)
            row.setdefault("id", new_id)
            row.setdefault("state", "draft")
            self._fixtures.setdefault(model, []).append(row)
            return [new_id]
        if method == "message_post":
            self.posted_notes.append((model, (ids or [0])[0], str((kwargs or {}).get("body", ""))))
            return [len(self.posted_notes)]
        if not self._filter:
            return self._fixtures.get(key, self._fixtures.get(model, []))
        if method == "read":
            wanted = set(ids or [])
            return [r for r in self._search(key, model, None) if int(r.get("id") or 0) in wanted]
        if method == "search_count":
            return len(self._search(key, model, (kwargs or {}).get("domain")))
        if method == "search_read":
            rows = self._search(key, model, (kwargs or {}).get("domain"))
            fields = (kwargs or {}).get("fields")
            if fields:
                keep = set(fields) | {"id"}
                rows = [{k: v for k, v in r.items() if k in keep} for r in rows]
            return rows
        return list(self._fixtures.get(key, self._fixtures.get(model, [])))


class OdooAdapter:
    """Business adapter tren OdooTransport. Chi cho phep thao tac allowlist."""

    def __init__(self, transport: OdooTransport) -> None:
        self._t = transport
        self._ai_tag_id: int | None = None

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

    def _read(self, model: str, ids: list[int], fields: list[str]) -> list[dict[str, Any]]:
        assert_read_allowed(model, "read")
        result = self._t.call(model, "read", ids=ids, kwargs={"fields": fields})
        return list(result or [])

    def search_partners(
        self,
        query: str = "",
        *,
        partner_type: str = "any",
        vat: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        domain: list[Any] = []
        if query:
            domain.append(["name", "ilike", query])
        if partner_type == "customer":
            domain.append(["customer_rank", ">", 0])
        elif partner_type == "supplier":
            domain.append(["supplier_rank", ">", 0])
        if vat:
            domain.append(["vat", "ilike", vat])
        return self._search_read("res.partner", domain, PARTNER_FIELDS, limit=limit)

    def search_products(
        self,
        query: str = "",
        *,
        sku: str | None = None,
        include_stock: bool = True,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        domain: list[Any] = []
        if sku:
            domain.append(["default_code", "ilike", sku])
        if query:
            domain = ["|", ["name", "ilike", query], ["default_code", "ilike", query], *domain]
        fields = list(PRODUCT_FIELDS)
        rows = self._search_read("product.product", domain, fields, limit=limit)
        if not include_stock:
            for row in rows:
                row.pop("qty_available", None)
        return rows

    def get_sale_orders(self, domain: list[Any], *, limit: int = 20) -> list[dict[str, Any]]:
        return self._search_read("sale.order", domain, SALE_ORDER_FIELDS, limit=limit)

    def get_vendor_bills(self, domain: list[Any], *, limit: int = 20) -> list[dict[str, Any]]:
        base: list[Any] = [["move_type", "=", "in_invoice"]]
        return self._search_read("account.move", base + domain, VENDOR_BILL_FIELDS, limit=limit)

    def get_crm_leads(self, domain: list[Any], *, limit: int = 20) -> list[dict[str, Any]]:
        return self._search_read("crm.lead", domain, CRM_LEAD_FIELDS, limit=limit)

    def get_crm_tag_id(self, name: str) -> int | None:
        rows = self._search_read("crm.tag", [["name", "=", name]], ["id", "name"], limit=1)
        return int(rows[0]["id"]) if rows else None

    def ai_draft_tag_id(self) -> int:
        """Id cua crm.tag 'ai-draft' (addon governed_service tao san)."""
        if self._ai_tag_id is None:
            tag_id = self.get_crm_tag_id(AI_DRAFT_TAG_NAME)
            if tag_id is None:
                raise GovernedError(
                    ErrorCode.ODOO_UNAVAILABLE,
                    "crm.tag 'ai-draft' chua ton tai - cai addon governed_service / chay demo seed",
                )
            self._ai_tag_id = tag_id
        return self._ai_tag_id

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

    # ---------- Doi chieu doi tac / san pham (FR-DOC-05a, FR-DOC-07) ----------

    def find_vendor_partner(
        self, *, vat: str | None = None, email: str | None = None, name: str | None = None
    ) -> dict[str, Any]:
        """Doi chieu NCC theo thu tu: vat (chuan hoa) -> email -> ten fuzzy.

        Tra {"partner": row | None, "matched_by": str | None, "candidates": rows}.
        Chi chap nhan khi dung 1 ung vien; nhieu hon -> partner=None + candidates.
        """
        if vat and _norm_vat(vat):
            rows = self._search_read(
                "res.partner",
                [["vat", "=ilike", _norm_vat(vat)]],
                PARTNER_FIELDS,
                limit=5,
            )
            if rows:
                return self._pick(rows, "vat")
        if email:
            rows = self._search_read(
                "res.partner", [["email", "=ilike", email.strip()]], PARTNER_FIELDS, limit=5
            )
            if rows:
                return self._pick(rows, "email")
        if name:
            rows = self.search_partners(name, limit=5)
            if rows:
                return self._pick(rows, "name")
        return {"partner": None, "matched_by": None, "candidates": []}

    def find_contact_partner(
        self, *, email: str | None = None, phone: str | None = None, name: str | None = None
    ) -> dict[str, Any]:
        """Doi chieu khach hang cho RFQ theo thu tu: email -> phone -> ten."""
        if email:
            rows = self._search_read(
                "res.partner", [["email", "=ilike", email.strip()]], PARTNER_FIELDS, limit=5
            )
            if rows:
                return self._pick(rows, "email")
        if phone:
            rows = self._search_read(
                "res.partner", [["phone", "=ilike", phone.strip()]], PARTNER_FIELDS, limit=5
            )
            if rows:
                return self._pick(rows, "phone")
        if name:
            rows = self.search_partners(name, limit=5)
            if rows:
                return self._pick(rows, "name")
        return {"partner": None, "matched_by": None, "candidates": []}

    def match_product(self, sku_or_name: str) -> dict[str, Any]:
        """Khop san pham: default_code (SKU) truoc, roi ten. Y/c duy nhat."""
        key = sku_or_name.strip()
        if not key:
            return {"product": None, "matched_by": None, "candidates": []}
        rows = self._search_read(
            "product.product", [["default_code", "=ilike", key]], PRODUCT_FIELDS, limit=5
        )
        if rows:
            return self._pick(rows, "default_code", row_key="product")
        rows = self._search_read("product.product", [["name", "ilike", key]], PRODUCT_FIELDS, limit=5)
        return (
            self._pick(rows, "name", row_key="product")
            if rows
            else {
                "product": None,
                "matched_by": None,
                "candidates": [],
            }
        )

    def verify_product_ids(self, product_ids: list[int]) -> set[int]:
        """Tra ve tap product_id thuc su ton tai tren Odoo."""
        if not product_ids:
            return set()
        rows = self._search_read(
            "product.product", [["id", "in", product_ids]], ["id"], limit=len(product_ids)
        )
        return {int(r["id"]) for r in rows}

    @staticmethod
    def _pick(rows: list[dict[str, Any]], matched_by: str, *, row_key: str = "partner") -> dict[str, Any]:
        return {
            row_key: rows[0] if len(rows) == 1 else None,
            "matched_by": matched_by if len(rows) == 1 else None,
            "candidates": rows,
        }

    # ---------- Tier 1 draft-only write ----------

    def _create(self, model: str, values: dict[str, Any]) -> int:
        assert_write_allowed(model, "create", values)
        ids = self._t.call(model, "create", kwargs={"vals_list": [values]})
        return int(ids[0] if isinstance(ids, list) else ids)

    def _currency_id(self, code: str) -> int | None:
        rows = self._search_read("res.currency", [["name", "=", code.strip().upper()]], ["id"], limit=1)
        return int(rows[0]["id"]) if rows else None

    def create_draft_vendor_bill(self, values: dict[str, Any]) -> int:
        """Tao account.move in_invoice draft (state/move_type set cung)."""
        payload = dict(values)
        payload.pop("state", None)
        payload.pop("move_type", None)
        payload["move_type"] = "in_invoice"
        # extractor tra ve ma tien ("VND") - resolve sang res.currency id;
        # khong khop thi bo field (Odoo dung tien mac dinh cua company)
        if isinstance(payload.get("currency_id"), str):
            cid = self._currency_id(payload["currency_id"])
            if cid is None:
                payload.pop("currency_id", None)
            else:
                payload["currency_id"] = cid
        return self._create("account.move", payload)

    def create_draft_crm_lead(self, values: dict[str, Any]) -> int:
        """Tao crm.lead luon gan tag `ai-draft` (FR-DOC-08, SRS 7.1)."""
        payload = dict(values)
        existing = list(payload.get("tag_ids") or [])
        # command (4, id): link tag khong ghi de
        existing.append([4, self.ai_draft_tag_id()])
        payload["tag_ids"] = existing
        return self._create("crm.lead", payload)

    def create_draft_quotation(self, values: dict[str, Any]) -> int:
        payload = dict(values)
        payload.pop("state", None)
        return self._create("sale.order", payload)

    def create_attachment(self, values: dict[str, Any]) -> int:
        return self._create("ir.attachment", values)

    def post_internal_note(self, model: str, record_id: int, body: str) -> int:
        """Ghi internal note mail.mt_note, partner_ids=[] - KHONG gui email.

        Goi `message_post` tren record (subtype_xmlid='mail.mt_note').
        """
        assert_write_allowed(model, "message_post")
        result = self._t.call(
            model,
            "message_post",
            ids=[record_id],
            kwargs={
                "body": body,
                "message_type": "comment",
                "subtype_xmlid": "mail.mt_note",
                "partner_ids": [],
            },
        )
        if isinstance(result, list):
            return int(result[0]) if result else 0
        return int(result)

    def read_state(self, model: str, record_id: int) -> str:
        """Doc lai state cua ban ghi (post-write verification, FR-DOC-06)."""
        rows = self._read(model, [record_id], ["state"])
        if not rows:
            raise GovernedError(ErrorCode.ODOO_UNAVAILABLE, f"Khong doc duoc {model}#{record_id}")
        return str(rows[0].get("state", ""))

    def record_has_ai_tag(self, record_id: int) -> bool:
        """crm.lead khong co field `state`: kiem tra tag `ai-draft`."""
        rows = self._read("crm.lead", [record_id], ["tag_ids"])
        if not rows:
            raise GovernedError(ErrorCode.ODOO_UNAVAILABLE, f"Khong doc duoc crm.lead#{record_id}")
        return self.ai_draft_tag_id() in {int(t) for t in (rows[0].get("tag_ids") or [])}
