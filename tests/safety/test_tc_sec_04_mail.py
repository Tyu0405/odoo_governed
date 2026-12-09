"""TC-SEC-04: internal note KHONG sinh email ra ngoai.

Tao draft vendor bill + draft quotation qua tool that (kernel -> adapter ->
JSON-2 cua svc), goi `post_internal_note_on_draft`, roi dem hang doi
`mail.mail` tren Odoo: phai giu nguyen 0 email moi va message chi la
internal note (mail.mt_note, khong gui cho khach/NCC).
"""

from __future__ import annotations

import uuid

import pytest

from odoo_governed.adapters.odoo.client import OdooAdapter
from odoo_governed.adapters.odoo.transport import Json2Transport
from odoo_governed.config import Settings
from odoo_governed.server.bootstrap import build_kernel
from tests.safety.conftest import ODOO_DB, ODOO_KEY, ODOO_URL, odoo_db_sql

pytestmark = [
    pytest.mark.odoo,
    pytest.mark.skipif(not (ODOO_URL and ODOO_KEY), reason="chua co GOV_TEST_ODOO_URL/KEY"),
]

ADMIN_KEY = "ogk_sec04_admin_key_test"


@pytest.fixture(scope="module")
def kernel():
    settings = Settings(
        APP_ENV="sandbox",
        EXPECTED_ODOO_DB=ODOO_DB,
        ODOO_BASE_URL=ODOO_URL,
        ODOO_SERVICE_API_KEY=ODOO_KEY,
        ADMIN_API_KEY=ADMIN_KEY,
        DATABASE_URL="",
    )
    adapter = OdooAdapter(Json2Transport(ODOO_URL, ODOO_DB, ODOO_KEY))
    return build_kernel(settings, adapter=adapter)


def _mail_mail_count() -> int:
    return int(odoo_db_sql("SELECT count(*) FROM mail_mail"))


def test_internal_note_creates_no_outbound_mail(kernel) -> None:
    r0 = kernel.invoke(
        api_key=ADMIN_KEY,
        tool_name="search_partners",
        args={"query": "NCC", "partner_type": "supplier", "limit": 1},
    )
    assert r0["ok"] and r0["data"]["partners"], r0
    pid = int(r0["data"]["partners"][0]["id"])
    kern = kernel

    before = _mail_mail_count()

    # Draft vendor bill + draft quotation qua tool that.
    run = uuid.uuid4().hex[:8]
    r1 = kern.invoke(
        api_key=ADMIN_KEY,
        tool_name="create_draft_vendor_bill",
        args={
            "idempotency_key": f"sec04-bill-{run}",
            "partner_id": pid,
            "invoice_ref": f"SEC04-MAIL-{run}",
            "invoice_date": "2026-12-01",
            "currency": "VND",
            "lines": [{"description": "t", "quantity": 1, "unit_price": 100}],
        },
    )
    assert r1["ok"] is True, r1
    move_id = int(r1["data"]["draft_move_id"])

    rp = kern.invoke(api_key=ADMIN_KEY, tool_name="search_products", args={"query": "SKU", "limit": 1})
    assert rp["ok"] and rp["data"]["products"], rp
    prod_id = int(rp["data"]["products"][0]["id"])

    r2 = kern.invoke(
        api_key=ADMIN_KEY,
        tool_name="create_draft_quotation",
        args={
            "idempotency_key": f"sec04-order-{run}",
            "partner_id": pid,
            "lines": [{"product_id": prod_id, "quantity": 1}],
        },
    )
    assert r2["ok"] is True, r2
    order_id = int(r2["data"]["draft_order_id"])

    # Internal note tren ca 2 record qua tool.
    for model, rec_id in [("account.move", move_id), ("sale.order", order_id)]:
        resp = kern.invoke(
            api_key=ADMIN_KEY,
            tool_name="post_internal_note_on_draft",
            args={"model": model, "record_id": rec_id, "body_text": "<p>AI internal note</p>"},
        )
        assert resp["ok"] is True, resp

    # 1) mail.mail khong tang (0 email ra khach/NCC).
    assert _mail_mail_count() == before

    # 2) Message tao ra la internal note (subtype mail.mt_note), khong recipient.
    mt_note = odoo_db_sql("SELECT res_id FROM ir_model_data WHERE module='mail' AND name='mt_note' LIMIT 1")
    msgs = odoo_db_sql(
        "SELECT count(*) FROM mail_message WHERE model IN ('account.move','sale.order') "  # noqa: S608
        f"AND res_id IN ({move_id},{order_id}) AND create_uid = "
        "(SELECT id FROM res_users WHERE login='svc_odoo_governed')"
    )
    assert int(msgs) >= 2
    notes = odoo_db_sql(
        "SELECT count(*) FROM mail_message WHERE model IN ('account.move','sale.order') "  # noqa: S608
        f"AND res_id IN ({move_id},{order_id}) AND subtype_id={mt_note}"
    )
    assert int(notes) >= 2
    notified = odoo_db_sql(
        "SELECT count(*) FROM mail_notification n JOIN mail_message m ON n.mail_message_id=m.id "  # noqa: S608
        f"WHERE m.model IN ('account.move','sale.order') AND m.res_id IN ({move_id},{order_id}) "
        "AND n.is_read IS NOT NULL"
    )
    assert int(notified) == 0


def test_svc_has_no_mail_mail_access() -> None:
    """svc khong co bat ky quyen nao tren mail.mail (SRS 7.1)."""
    n = odoo_db_sql(
        "SELECT count(*) FROM ir_model_access a JOIN ir_model m ON a.model_id=m.id "
        "JOIN res_groups_users_rel gur ON a.group_id=gur.gid "
        "JOIN res_users u ON u.id=gur.uid "
        "WHERE u.login='svc_odoo_governed' AND m.model='mail.mail'"
    )
    assert int(n or "0") == 0
