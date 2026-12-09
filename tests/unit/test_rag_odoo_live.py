"""FR-RAG-04 + TC-SEC-09: hybrid_rag_query noi Odoo live (FakeOdoo)."""

from __future__ import annotations

import re

from odoo_governed.adapters.odoo.client import FakeOdooTransport, OdooAdapter
from odoo_governed.rag.odoo_live import extract_odoo_intents, fetch_odoo_live
from tests.conftest import KEY_ADMIN, KEY_FINANCE, KEY_SALES, invoke

_ODOO_RE = re.compile(r"\[ODOO: product\.product#\d+")
_DOC_RE = re.compile(r"\[DOC: [^\]]+chunk:[0-9a-f\-]+\]")


def _allow_all(_tool: str) -> tuple[bool, tuple[str, ...]]:
    return True, ()


ALLOW_ALL = _allow_all


# ---------- intent extraction ----------


def test_extract_intents_sku_email_vat_refs() -> None:
    i = extract_odoo_intents(
        "Ton kho SKU-102 con bao nhieu, email a@b.com, VAT SB-VN00000101, bao gia S00042, hoa don INV-0017"
    )
    assert "SKU-102" in i.skus
    assert "a@b.com" in i.emails
    assert "SBVN00000101" in i.vats
    assert "S00042" in i.order_refs
    assert "INV-0017" in i.invoice_refs
    assert not i.is_empty()


def test_extract_intents_partner_and_product_names() -> None:
    i = extract_odoo_intents(
        'NCC Demo Sao Mai con no khong? Khach hang "Cong ty Demo Alpha" mua san pham "Chuot khong day"'
    )
    assert any(n.startswith("NCC Demo Sao Mai") for n in i.partner_names)
    assert any("Cong ty Demo Alpha" in n for n in i.partner_names)
    assert any("Chuot khong day" in n for n in i.product_names)


def test_extract_intents_empty_for_policy_question() -> None:
    i = extract_odoo_intents("chinh sach chiet khau toi da bao nhieu phan tram")
    assert i.is_empty()


# ---------- fetch_odoo_live (adapter + policy gate) ----------


def _adapter() -> tuple[OdooAdapter, FakeOdooTransport]:
    t = FakeOdooTransport(
        {
            "product.product": [
                {
                    "id": 201,
                    "default_code": "SKU-101",
                    "name": "May tinh xach tay Demo v1",
                    "list_price": 15000000,
                    "standard_price": 9000000,
                    "uom_id": [1, "Units"],
                    "qty_available": 42,
                }
            ],
            "res.partner": [
                {"id": 101, "name": "NCC Demo Sao Mai", "vat": "SB-VN00000101", "email": "s@d.com"}
            ],
            "sale.order": [{"id": 7, "name": "S00042", "state": "draft", "amount_total": 100}],
        }
    )
    return OdooAdapter(t), t


def test_fetch_product_by_sku() -> None:
    adapter, _t = _adapter()
    res = fetch_odoo_live(adapter, extract_odoo_intents("ton kho SKU-101"), check_tool=ALLOW_ALL)
    assert len(res.records) == 1
    r = res.records[0]
    assert (r["model"], r["id"]) == ("product.product", 201)
    assert "ton kho 42" in r["summary"]
    assert r["citation"].startswith("[ODOO: product.product#201")


def test_fetch_respects_tool_gate_and_redaction() -> None:
    adapter, t = _adapter()
    calls = {"get_vendor_bills": (False, ()), "search_products": (True, ("standard_price",))}
    res = fetch_odoo_live(
        adapter,
        extract_odoo_intents("SKU-101 con hang? hoa don INV-0017"),
        check_tool=lambda name: calls.get(name, (False, ())),
    )
    models = {r["model"] for r in res.records}
    assert "account.move" not in models  # tool bi deny -> khong lookup
    assert not [c for c in t.calls if c[0] == "account.move"]
    prod = next(r for r in res.records if r["model"] == "product.product")
    assert "standard_price" not in prod["fields"] and "standard_price" not in prod["summary"]


def test_fetch_partner_unique_via_trimmed_phrase(odoo_transport) -> None:
    adapter = OdooAdapter(odoo_transport)
    res = fetch_odoo_live(
        adapter,
        extract_odoo_intents("NCC Demo Sao Mai con giao hang dung hen khong"),
        check_tool=ALLOW_ALL,
    )
    assert any(r["model"] == "res.partner" and r["id"] == 101 for r in res.records)


# ---------- kernel e2e (TC-SEC-09) ----------


def test_tc_sec_09_sales_stock_plus_policy(kernel_with_rag, odoo_transport) -> None:
    """Role sales: answer co ca citation ODOO (ton kho SKU) lan DOC (chinh sach)."""
    resp = invoke(
        kernel_with_rag,
        KEY_SALES,
        "hybrid_rag_query",
        {
            "question": "chiet khau sales manager phe duyet cho SKU-101",
            "top_k": 5,
        },
    )
    assert resp["ok"] is True, resp
    md = resp["data"]["answer_markdown"]
    assert _ODOO_RE.search(md) and _DOC_RE.search(md)
    assert any(c.startswith("[ODOO: product.product#201") for c in resp["citations"])
    assert resp["data"]["odoo_records_used"] >= 1
    # Field redaction: sales khong bao gio thay gia von
    assert "standard_price" not in str(resp) and "9,000,000" not in str(resp)
    assert resp["warnings"] == []


def test_finance_sees_cost_price(kernel_with_rag) -> None:
    """Finance khong bi redact standard_price tren search_products."""
    resp = invoke(
        kernel_with_rag,
        KEY_ADMIN,
        "hybrid_rag_query",
        {"question": "gia von cua SKU-101 la bao nhieu", "top_k": 5},
    )
    assert resp["ok"] is True, resp
    rec = next(r for r in resp["data"]["odoo_records"] if r["model"] == "product.product")
    assert rec["fields"].get("standard_price") == 9000000


def test_odoo_only_answer_when_docs_miss(kernel_with_rag) -> None:
    """Chi co du lieu Odoo (docs khong khop) van tra loi duoc - khong abstain."""
    resp = invoke(
        kernel_with_rag,
        KEY_SALES,
        "hybrid_rag_query",
        {"question": "SKU-101 qty", "include_odoo_live": True},
    )
    assert resp["ok"] is True, resp
    assert resp["data"]["odoo_records_used"] == 1
    assert "[ODOO: product.product#201" in resp["data"]["answer_markdown"]


def test_include_odoo_live_false_skips_odoo(kernel_with_rag, odoo_transport) -> None:
    calls_before = list(odoo_transport.calls)
    resp = invoke(
        kernel_with_rag,
        KEY_SALES,
        "hybrid_rag_query",
        {"question": "chiet khau sales manager phe duyet cho SKU-101", "include_odoo_live": False},
    )
    assert resp["ok"] is True, resp
    assert odoo_transport.calls == calls_before  # khong goi Odoo
    assert resp["data"]["odoo_records_used"] == 0
    assert "[ODOO:" not in resp["data"]["answer_markdown"]


def test_sales_denied_vendor_bills_lookup(kernel_with_rag, odoo_transport) -> None:
    """Sales bi deny get_vendor_bills -> RAG khong cham account.move."""
    calls_before = list(odoo_transport.calls)
    resp = invoke(
        kernel_with_rag,
        KEY_SALES,
        "hybrid_rag_query",
        {"question": "hoa don INV-0017 cua NCC Sao Mai dang o trang thai nao"},
    )
    odoo_calls = [c for c in odoo_transport.calls if c not in calls_before]
    assert not any(c[0] == "account.move" for c in odoo_calls)
    if resp["ok"]:
        assert "[ODOO: account.move" not in resp["data"]["answer_markdown"]


def test_abstain_when_nothing_found(kernel_with_rag) -> None:
    resp = invoke(
        kernel_with_rag,
        KEY_FINANCE,
        "hybrid_rag_query",
        {"question": "weather forecast tokyo umbrella", "include_odoo_live": True},
    )
    assert resp["ok"] is False
    assert resp["error"]["code"] == "INSUFFICIENT_EVIDENCE"
