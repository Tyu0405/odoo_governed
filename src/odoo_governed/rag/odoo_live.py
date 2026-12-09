"""FR-RAG-04: trich intent Odoo tu cau hoi + fetch ban ghi live qua OdooAdapter.

Khong co LLM: heuristic regex/tu khoa. Chi lookup khi cau hoi chua dinh danh
cu the (SKU, email, VAT, ten partner sau marker, ma don hang/hoa don) -
khong bao gio quet trang du lieu ERP vao context.

RBAC: moi nhom lookup di qua `check_tool(tool_name)` do handler cung cap
(quyet dinh policy tren tool Tier 0 tuong ung: search_products,
search_partners, get_sale_orders, get_vendor_bills). Tool bi deny cho role
-> bo qua nhom du lieu do; field redaction cua ca tool goc lan tool RAG duoc
ap len row truoc khi dua vao answer (vd standard_price voi role sales).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from odoo_governed.adapters.odoo.client import OdooAdapter

# ---------- intent extraction ----------

_SKU_RE = re.compile(r"\bSKU[-_ ]?(\d{1,6})\b", re.IGNORECASE)
_CODE_RE = re.compile(r"\b([A-Z]{2,6}-\d{2,8})\b")
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b")
_VAT_RE = re.compile(r"\b[A-Z]{1,4}-?VN\d{6,}\b")
_ORDER_RE = re.compile(r"\b(?:SO-\d{2,}|SO\d{3,}|S\d{5,})\b")
_INVOICE_RE = re.compile(r"\b(?:INV|BILL)[-_ ]?[A-Z]{0,4}[-_ ]?\d{2,}\b")

# Ten partner sau marker; ten that thuong bat dau bang marker (vd "NCC Demo Sao Mai").
_PARTNER_PHRASE_RE = re.compile(
    r"\b((?:công ty|cong ty|cty|ncc)\s+[\wÀ-ỹ.]+(?:[ \t]+[\wÀ-ỹ.]+){0,4})", re.IGNORECASE
)
_NAMED_PARTNER_RE = re.compile(
    r"\b(?:khách hàng|khach hang|đối tác|doi tac|nhà cung cấp|nha cung cap)"
    r"[ \t]+(?:\"([^\"]{2,80})\"|([A-ZÀ-Ỹ0-9][\wÀ-ỹ.]+(?:[ \t]+[\wÀ-ỹ.]+){0,4}))",
    re.IGNORECASE,
)
_PRODUCT_PHRASE_RE = re.compile(
    r"\b(?:sản phẩm|san pham|product|mã hàng|ma hang)"
    r"[ \t]+(?:\"([^\"]{2,80})\"|([\wÀ-ỹ.-]+(?:[ \t]+[\wÀ-ỹ.-]+){0,4}))",
    re.IGNORECASE,
)

_MAX_PER_KIND = 3
_MAX_RECORDS = 8


@dataclass(frozen=True)
class OdooLiveIntents:
    """Dinh danh Odoo trich duoc tu cau hoi; rong -> khong lookup."""

    skus: tuple[str, ...] = ()
    emails: tuple[str, ...] = ()
    vats: tuple[str, ...] = ()
    partner_names: tuple[str, ...] = ()
    product_names: tuple[str, ...] = ()
    order_refs: tuple[str, ...] = ()
    invoice_refs: tuple[str, ...] = ()

    def is_empty(self) -> bool:
        return not any(
            (
                self.skus,
                self.emails,
                self.vats,
                self.partner_names,
                self.product_names,
                self.order_refs,
                self.invoice_refs,
            )
        )


def _spans(*res: re.Pattern[str], text: str) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for r in res:
        out.extend(m.span() for m in r.finditer(text))
    return out


def _outside(pos: tuple[int, int], spans: list[tuple[int, int]]) -> bool:
    return all(pos[1] <= s or pos[0] >= e for s, e in spans)


def extract_odoo_intents(question: str) -> OdooLiveIntents:
    """Trich dinh danh Odoo (SKU/email/VAT/ten/ref) tu cau hoi tu do."""
    q = question or ""
    skus = {f"SKU-{m.group(1)}" for m in _SKU_RE.finditer(q)}
    vats = {re.sub(r"[^0-9A-Za-z]", "", m.group(0)).upper() for m in _VAT_RE.finditer(q)}
    orders = {m.group(0).replace(" ", "-") for m in _ORDER_RE.finditer(q)}
    invoices = {re.sub(r"[ _]", "-", m.group(0)).upper() for m in _INVOICE_RE.finditer(q)}
    occupied = _spans(_VAT_RE, _ORDER_RE, _INVOICE_RE, _SKU_RE, text=q)
    codes = {
        m.group(1)
        for m in _CODE_RE.finditer(q)
        if _outside(m.span(), occupied) and not m.group(1).upper().startswith("SKU")
    }
    partner_names = [m.group(1).strip(" .,:;!?-'\"") for m in _PARTNER_PHRASE_RE.finditer(q)]
    partner_names += [
        (m.group(1) or m.group(2) or "").strip(" .,:;!?-'\"") for m in _NAMED_PARTNER_RE.finditer(q)
    ]
    product_names = [
        (m.group(1) or m.group(2) or "").strip(" .,:;!?-'\"") for m in _PRODUCT_PHRASE_RE.finditer(q)
    ]
    return OdooLiveIntents(
        skus=tuple(sorted(skus | codes))[:_MAX_PER_KIND],
        emails=tuple(dict.fromkeys(_EMAIL_RE.findall(q)))[:_MAX_PER_KIND],
        vats=tuple(sorted(vats))[:_MAX_PER_KIND],
        partner_names=tuple(dict.fromkeys(n for n in partner_names if n))[:_MAX_PER_KIND],
        product_names=tuple(dict.fromkeys(n for n in product_names if n))[:_MAX_PER_KIND],
        order_refs=tuple(sorted(orders))[:_MAX_PER_KIND],
        invoice_refs=tuple(sorted(invoices))[:_MAX_PER_KIND],
    )


# ---------- citation + formatting ----------


def odoo_citation(model: str, rec_id: int, display: str = "", *, now: datetime | None = None) -> str:
    """Citation Odoo verifiable: `[ODOO: <model>#<id> (<display>) @ <iso_utc>]`."""
    ts = (now or datetime.now(UTC)).isoformat()
    return f"[ODOO: {model}#{rec_id} ({display}) @ {ts}]"


def _fmt_num(v: Any) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return f"{f:,.0f}" if f == int(f) else f"{f:,.2f}"


def _uom_name(v: Any) -> str:
    if isinstance(v, (list, tuple)) and len(v) > 1:
        return str(v[1])
    return str(v) if v else ""


def summarize_row(model: str, row: dict[str, Any]) -> str:
    """Tom tat 1 dong Odoo thanh text co the trich dan (da redact truoc do)."""
    name = str(row.get("name") or row.get("ref") or f"{model}#{row.get('id', '?')}")
    if model == "product.product":
        parts = [f'product.product#{row.get("id")} "{name}"']
        if row.get("default_code"):
            parts.append(f"SKU {row['default_code']}")
        if "qty_available" in row:
            parts.append(f"ton kho {_fmt_num(row['qty_available'])} {_uom_name(row.get('uom_id'))}".rstrip())
        if "list_price" in row:
            parts.append(f"gia niem yet {_fmt_num(row['list_price'])}")
        if "standard_price" in row:
            parts.append(f"gia von {_fmt_num(row['standard_price'])}")
        return ": ".join([parts[0], ", ".join(parts[1:])]) if len(parts) > 1 else parts[0]
    if model == "res.partner":
        extras = [str(row[k]) for k in ("vat", "email", "phone") if row.get(k)]
        return f'res.partner#{row.get("id")} "{name}"' + (f" ({', '.join(extras)})" if extras else "")
    if model == "sale.order":
        return (
            f'sale.order#{row.get("id")} "{name}": trang thai {row.get("state", "?")}'
            f", tong {_fmt_num(row.get('amount_total', 0))}"
            + (f", ngay {row['date_order']}" if row.get("date_order") else "")
        )
    if model == "account.move":
        ref = row.get("ref") or name
        return (
            f'account.move#{row.get("id")} "{ref}": trang thai {row.get("state", "?")}'
            f", tong {_fmt_num(row.get('amount_total', 0))}"
        )
    return f'{model}#{row.get("id")} "{name}"'


def _redact(row: dict[str, Any], fields: set[str]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if k not in fields} if fields else dict(row)


# ---------- fetch ----------


@dataclass
class OdooLiveResult:
    records: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# check_tool(tool_name) -> (allowed, redacted_fields) - quyet dinh policy cua
# caller tren tool Tier 0 tuong ung, do handler cung cap.
ToolGate = Callable[[str], tuple[bool, tuple[str, ...]]]


def _unique_partner(adapter: OdooAdapter, phrase: str) -> tuple[dict[str, Any] | None, bool]:
    """Tim partner duy nhat bang ten; cat bot tu cuoi khi khong khop.

    Tra (row, ambiguous): ambiguous=True khi co >1 ung vien o moi do dai.
    """
    words = phrase.split()
    saw_candidates = False
    for n in range(len(words), 1, -1):
        cand = " ".join(words[:n])
        m = adapter.find_contact_partner(name=cand)
        if m["partner"]:
            return m["partner"], False
        saw_candidates = saw_candidates or bool(m["candidates"])
    return None, saw_candidates


def fetch_odoo_live(
    adapter: OdooAdapter,
    intents: OdooLiveIntents,
    *,
    check_tool: ToolGate,
    extra_redacted: Iterable[str] = (),
    max_records: int = _MAX_RECORDS,
    now: datetime | None = None,
) -> OdooLiveResult:
    """Goi OdooAdapter (read-only, allowlist) lay ban ghi that cho RAG answer.

    Moi record: {model, id, display, summary, citation, fields}. Citation dung
    1 timestamp cho ca batch de verify nhat quan.
    """
    ts = now or datetime.now(UTC)
    base_redacted = set(extra_redacted)
    result = OdooLiveResult()
    seen: set[tuple[str, int]] = set()

    def _add(model: str, rows: Iterable[dict[str, Any]], tool_redacted: tuple[str, ...]) -> None:
        redacted = base_redacted | set(tool_redacted)
        for row in rows:
            rid = int(row.get("id") or 0)
            if not rid or (model, rid) in seen or len(result.records) >= max_records:
                continue
            seen.add((model, rid))
            clean = _redact(row, redacted)
            display = str(row.get("name") or row.get("ref") or f"{model}#{rid}")
            result.records.append(
                {
                    "model": model,
                    "id": rid,
                    "display": display,
                    "summary": summarize_row(model, clean),
                    "citation": odoo_citation(model, rid, display, now=ts),
                    "fields": clean,
                }
            )

    def _product_lookup(key: str, red: tuple[str, ...]) -> None:
        m = adapter.match_product(key)
        if m["product"]:
            _add("product.product", [m["product"]], red)
        elif m["candidates"]:
            result.warnings.append("ODOO_LIVE_AMBIGUOUS")

    # ---- product.product (search_products) ----
    if intents.skus or intents.product_names:
        ok, red = check_tool("search_products")
        if ok:
            for sku in intents.skus:
                _product_lookup(sku, red)
            for name in intents.product_names:
                _product_lookup(name, red)

    # ---- res.partner (search_partners) ----
    if intents.emails or intents.vats or intents.partner_names:
        ok, red = check_tool("search_partners")
        if ok:
            for email in intents.emails:
                m = adapter.find_contact_partner(email=email)
                if m["partner"]:
                    _add("res.partner", [m["partner"]], red)
                elif m["candidates"]:
                    result.warnings.append("ODOO_LIVE_AMBIGUOUS")
            for vat in intents.vats:
                m = adapter.find_vendor_partner(vat=vat)
                if m["partner"]:
                    _add("res.partner", [m["partner"]], red)
                elif m["candidates"]:
                    result.warnings.append("ODOO_LIVE_AMBIGUOUS")
            for phrase in intents.partner_names:
                row, ambiguous = _unique_partner(adapter, phrase)
                if row:
                    _add("res.partner", [row], red)
                elif ambiguous:
                    result.warnings.append("ODOO_LIVE_AMBIGUOUS")

    # ---- sale.order (get_sale_orders) ----
    if intents.order_refs:
        ok, red = check_tool("get_sale_orders")
        if ok:
            for ref in intents.order_refs:
                _add("sale.order", adapter.get_sale_orders([["name", "=", ref]], limit=3), red)

    # ---- account.move (get_vendor_bills) ----
    if intents.invoice_refs:
        ok, red = check_tool("get_vendor_bills")
        if ok:
            for ref in intents.invoice_refs:
                _add("account.move", adapter.get_vendor_bills([["ref", "=", ref]], limit=3), red)

    result.warnings = sorted(set(result.warnings))
    return result
