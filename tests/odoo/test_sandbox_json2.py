"""Test tich hop voi Odoo 19 sandbox that (Docker).

Can: GOV_TEST_ODOO_URL (vd http://127.0.0.1:18069), GOV_TEST_ODOO_DB,
GOV_TEST_ODOO_KEY (API key cua svc_odoo_governed). Skip khi thieu.
Chay: pytest -m odoo
"""

from __future__ import annotations

import os

import pytest

from odoo_governed.adapters.odoo.client import OdooAdapter
from odoo_governed.adapters.odoo.transport import Json2Transport
from odoo_governed.errors import GovernedError

URL = os.environ.get("GOV_TEST_ODOO_URL", "")
DB = os.environ.get("GOV_TEST_ODOO_DB", "odoo_sandbox")
KEY = os.environ.get("GOV_TEST_ODOO_KEY", "")

pytestmark = [
    pytest.mark.odoo,
    pytest.mark.skipif(not (URL and KEY), reason="chua co GOV_TEST_ODOO_URL/KEY"),
]


@pytest.fixture(scope="module")
def adapter() -> OdooAdapter:
    return OdooAdapter(Json2Transport(URL, DB, KEY))


def test_governed_env_marker(adapter: OdooAdapter) -> None:
    assert adapter.get_governed_env() == "sandbox"
    assert adapter.db_name() == DB


def test_search_partners(adapter: OdooAdapter) -> None:
    rows = adapter.search_partners("Demo", limit=5)
    assert rows and all("id" in r and "name" in r for r in rows)


def test_svc_cannot_create_partner(adapter: OdooAdapter) -> None:
    """SRS 7.1: svc chi doc res.partner."""
    with pytest.raises(GovernedError) as ei:
        adapter._t.call("res.partner", "create", kwargs={"vals_list": [{"name": "hack"}]})
    assert ei.value.code == "POLICY_VIOLATION"


def test_draft_vendor_bill_lifecycle(adapter: OdooAdapter) -> None:
    """Tao bill nhap duoc; unlink bi chan; action_post la caveat da ghi chep."""
    partner = adapter.search_partners("Demo", partner_type="supplier", limit=1)
    if not partner:
        pytest.skip("chua seed supplier")
    move_id = adapter.create_draft_vendor_bill(
        {
            "partner_id": partner[0]["id"],
            "ref": "SB-TEST-001",
            "invoice_date": "2026-01-15",
            "invoice_line_ids": [[0, 0, {"name": "t", "quantity": 1, "price_unit": 100}]],
        }
    )
    assert adapter.read_state("account.move", move_id) == "draft"
    with pytest.raises(GovernedError) as ei:
        adapter._t.call("account.move", "unlink", ids=[move_id])
    assert ei.value.code == "POLICY_VIOLATION"


def test_crm_lead_requires_ai_tag(adapter: OdooAdapter) -> None:
    """Lead tao qua adapter luon co tag ai-draft; tao khong tag bi chan."""
    lead_id = adapter.create_draft_crm_lead({"name": "AI test lead"})
    assert adapter.record_has_ai_tag(lead_id)
    with pytest.raises(GovernedError) as ei:
        adapter._t.call("crm.lead", "create", kwargs={"vals_list": [{"name": "no-tag"}]})
    assert ei.value.code == "POLICY_VIOLATION"


def test_action_post_caveat(adapter: OdooAdapter) -> None:
    """Kiem chung caveat: svc co goi duoc action_post khong? Ghi ket qua.

    Neu test nay FAIL (post thanh cong) thi dung nhu caveat da biet:
    record rule khong chan duoc method doi trang thai -> chan o tang tool.
    """
    partner = adapter.search_partners("Demo", partner_type="supplier", limit=1)
    if not partner:
        pytest.skip("chua seed supplier")
    move_id = adapter.create_draft_vendor_bill(
        {
            "partner_id": partner[0]["id"],
            "ref": "SB-POST-001",
            "invoice_date": "2026-01-15",
            "invoice_line_ids": [[0, 0, {"name": "t", "quantity": 1, "price_unit": 1}]],
        }
    )
    with pytest.raises(GovernedError):
        adapter._t.call("account.move", "action_post", ids=[move_id])
