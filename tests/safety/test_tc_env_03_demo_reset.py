"""TC-ENV-03: `odoo-gov demo reset` < 60 giay va tra ve dung du lieu goc.

Nghiep vu: tao vai ban ghi AI draft + sua 1 dong du lieu seed, chay
`demo reset`, verify (a) thoi gian < 60s, (b) ban ghi draft bi xoa,
(c) du lieu seed khoi phuc nguyen trang.

CANH BAO: reset xoa ban ghi do svc tao tren sandbox dung chung -> chay
test nay CUOI CUNG trong bo an toan.
"""

from __future__ import annotations

import time
import uuid

import pytest

from tests.safety.conftest import (
    ODOO_DB,
    ODOO_KEY,
    ODOO_URL,
    RawOdoo,
    gov_cli,
    odoo_db_sql,
)

pytestmark = [
    pytest.mark.odoo,
    pytest.mark.skipif(not (ODOO_URL and ODOO_KEY), reason="chua co GOV_TEST_ODOO_URL/KEY"),
]

SEED_TABLES = ["res_partner", "product_template", "sale_order", "account_move", "crm_lead"]


def _counts() -> dict[str, int]:
    return {t: int(odoo_db_sql(f"SELECT count(*) FROM {t}")) for t in SEED_TABLES}  # noqa: S608


def test_demo_reset_restores_seed_under_60s() -> None:
    odoo = RawOdoo()
    supplier = odoo.search_read("res.partner", [["supplier_rank", ">", 0]], ["id"], limit=1)
    assert supplier, "chua seed supplier"
    pid = int(supplier[0]["id"])

    baseline = _counts()
    prod_row = odoo_db_sql("SELECT id || '|' || list_price FROM product_template ORDER BY id LIMIT 1").split(
        "|"
    )
    prod_id, prod_before = prod_row[0], prod_row[1]

    # 1) Gay nhieu: 3 ban ghi AI draft + sua ten 1 product seed.
    move_id = odoo.create(
        "account.move",
        {
            "move_type": "in_invoice",
            "partner_id": pid,
            "ref": f"ENV03-{uuid.uuid4().hex[:8]}",
            "invoice_date": "2026-12-01",
        },
    )
    order_id = odoo.create("sale.order", {"partner_id": pid})
    tag = odoo.search_read("crm.tag", [["name", "=", "ai-draft"]], ["id"], limit=1)
    lead_id = odoo.create("crm.lead", {"name": "ENV03 lead", "tag_ids": [[4, int(tag[0]["id"])]]})
    odoo_db_sql(f"UPDATE product_template SET list_price=424242 WHERE id={prod_id}")  # noqa: S608
    assert _counts()["account_move"] == baseline["account_move"] + 1

    # 2) demo reset qua subprocess that, do thoi gian.
    env = {
        "APP_ENV": "sandbox",
        "PROD_LOCK": "false",
        "EXPECTED_ODOO_DB": ODOO_DB,
        "ODOO_BASE_URL": ODOO_URL,
        "ODOO_SERVICE_API_KEY": ODOO_KEY,
        "DATABASE_URL": "",
    }
    t0 = time.monotonic()
    proc = gov_cli(["demo", "reset"], env)
    elapsed = time.monotonic() - t0
    assert proc.returncode == 0, f"demo reset loi:\n{proc.stdout}\n{proc.stderr}"
    assert elapsed < 60, f"demo reset mat {elapsed:.1f}s (>60s)"

    # 3) Ban ghi AI draft da bi xoa, du lieu seed khoi phuc.
    # (Khong so counts tuyet doi vi sandbox dung chung co the chua residue;
    # dung tieu chi cua odoo_reset.py: khong con draft do svc tao / lead
    # ai-draft / message cua svc; partner/product seed giu nguyen.)
    svc_uid = odoo_db_sql("SELECT id FROM res_users WHERE login='svc_odoo_governed'")
    for table, extra in [
        ("account_move", "state='draft' AND move_type='in_invoice'"),
        ("sale_order", "state='draft'"),
        ("ir_attachment", "true"),
        ("mail_message", "true"),
    ]:
        n = odoo_db_sql(f"SELECT count(*) FROM {table} WHERE create_uid={svc_uid} AND {extra}")  # noqa: S608
        assert int(n) == 0, f"con {n} {table} do svc tao sau reset"
    n_leads = odoo_db_sql(
        "SELECT count(*) FROM crm_lead l JOIN crm_tag_rel r ON l.id=r.lead_id "
        "JOIN crm_tag t ON t.id=r.tag_id WHERE t.name->>'en_US'='ai-draft'"
    )
    assert int(n_leads) == 0
    assert odoo.search_count("account.move", [["id", "=", move_id]]) == 0
    assert odoo.search_count("sale.order", [["id", "=", order_id]]) == 0
    assert odoo.search_count("crm.lead", [["id", "=", lead_id]]) == 0
    after = _counts()
    assert after["res_partner"] == baseline["res_partner"]
    assert after["product_template"] == baseline["product_template"]
    assert odoo_db_sql(f"SELECT list_price FROM product_template WHERE id={prod_id}") == prod_before  # noqa: S608
