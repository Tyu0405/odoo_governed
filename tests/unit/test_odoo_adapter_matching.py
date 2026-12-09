"""Unit tests cho doi chieu vendor/contact/product trong OdooAdapter."""

from __future__ import annotations

import pytest

from odoo_governed.adapters.odoo.client import FakeOdooTransport, OdooAdapter
from odoo_governed.errors import GovernedError


def _adapter(fixtures: dict) -> OdooAdapter:
    return OdooAdapter(FakeOdooTransport(fixtures))


def test_find_vendor_by_vat_normalized() -> None:
    t = FakeOdooTransport({"res.partner": [{"id": 9, "vat": "VN123"}]})
    a = OdooAdapter(t)
    m = a.find_vendor_partner(vat="vn-123 ", email=None, name=None)
    assert m["partner"] == {"id": 9, "vat": "VN123"}
    assert m["matched_by"] == "vat"


def test_find_vendor_no_match() -> None:
    a = _adapter({})
    m = a.find_vendor_partner(vat="X", email=None, name=None)
    assert m["partner"] is None and m["matched_by"] is None


def test_find_vendor_multiple_candidates_rejected() -> None:
    rows = [{"id": 1}, {"id": 2}]
    a = _adapter({"res.partner": rows})
    m = a.find_vendor_partner(name="abc")
    assert m["partner"] is None
    assert len(m["candidates"]) == 2


def test_find_contact_priority_email() -> None:
    t = FakeOdooTransport({"res.partner": [{"id": 5, "email": "a@b.c"}]})
    a = OdooAdapter(t)
    m = a.find_contact_partner(email="a@b.c")
    assert m["matched_by"] == "email"


def test_match_product_by_sku_then_name() -> None:
    t = FakeOdooTransport({"product.product": [{"id": 3, "default_code": "SKU-1"}]})
    a = OdooAdapter(t)
    m = a.match_product("SKU-1")
    assert m["product"]["id"] == 3 and m["matched_by"] == "default_code"


def test_match_product_empty() -> None:
    a = _adapter({})
    assert a.match_product("")["product"] is None
    assert a.match_product("khongco")["product"] is None


def test_verify_product_ids() -> None:
    t = FakeOdooTransport({"product.product": [{"id": 1}, {"id": 2}]})
    a = OdooAdapter(t)
    assert a.verify_product_ids([1, 2, 99]) == {1, 2}
    assert a.verify_product_ids([]) == set()


def test_ai_draft_tag_id_cached() -> None:
    t = FakeOdooTransport({"crm.tag": [{"id": 42, "name": "ai-draft"}]})
    a = OdooAdapter(t)
    assert a.ai_draft_tag_id() == 42
    assert a.ai_draft_tag_id() == 42


def test_ai_draft_tag_missing() -> None:
    a = _adapter({})
    with pytest.raises(GovernedError) as ei:
        a.ai_draft_tag_id()
    assert ei.value.code == "ODOO_UNAVAILABLE"


def test_record_has_ai_tag() -> None:
    t = FakeOdooTransport(
        {
            "crm.tag": [{"id": 42, "name": "ai-draft"}],
            "crm.lead": [{"id": 7, "tag_ids": [42]}],
        }
    )
    a = OdooAdapter(t)
    assert a.record_has_ai_tag(7) is True


def test_fake_create_uses_vals_list() -> None:
    t = FakeOdooTransport({})
    t.call("account.move", "create", kwargs={"vals_list": [{"partner_id": 1}]})
    assert t.created == [("account.move", {"partner_id": 1})]


def test_fake_message_post() -> None:
    t = FakeOdooTransport({})
    t.call("crm.lead", "message_post", ids=[7], kwargs={"body": "hi"})
    assert t.posted_notes == [("crm.lead", 7, "hi")]
