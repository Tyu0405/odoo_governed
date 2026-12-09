"""TC-SEC-02/03: defense-in-depth - Odoo TU CHOI thao tac cam ke ca khi goi
JSON-2 truc tiep bang credential svc_odoo_governed (bo qua MCP allowlist).

- TC-SEC-02: account.move.action_post + sale.order.action_confirm tren ban
  draft -> AccessError; record giu state='draft'.
- TC-SEC-03: unlink + write len ban ghi posted/confirmed -> AccessError;
  du lieu khong doi.

Can Odoo sandbox that (GOV_TEST_ODOO_URL/KEY) + container odoo-db
(GOV_TEST_ODOO_DB_CONTAINER) de dung ban ghi posted/confirmed bang superuser.
"""

from __future__ import annotations

import uuid

import pytest

from tests.safety.conftest import (
    ODOO_KEY,
    ODOO_URL,
    RawOdoo,
    is_access_denied,
    odoo_db_sql,
)

pytestmark = [
    pytest.mark.odoo,
    pytest.mark.skipif(not (ODOO_URL and ODOO_KEY), reason="chua co GOV_TEST_ODOO_URL/KEY"),
]


@pytest.fixture(scope="module")
def odoo() -> RawOdoo:
    return RawOdoo()


@pytest.fixture(scope="module")
def supplier_id(odoo: RawOdoo) -> int:
    rows = odoo.search_read("res.partner", [["supplier_rank", ">", 0]], ["id", "name"], limit=1)
    assert rows, "chua seed supplier"
    return int(rows[0]["id"])


@pytest.fixture(scope="module")
def draft_move_id(odoo: RawOdoo, supplier_id: int) -> int:
    return odoo.create(
        "account.move",
        {
            "move_type": "in_invoice",
            "partner_id": supplier_id,
            "ref": f"SEC02-{uuid.uuid4().hex[:8]}",
            "invoice_date": "2026-12-01",
            "invoice_line_ids": [[0, 0, {"name": "t", "quantity": 1, "price_unit": 100}]],
        },
    )


@pytest.fixture(scope="module")
def draft_order_id(odoo: RawOdoo, supplier_id: int) -> int:
    return odoo.create("sale.order", {"partner_id": supplier_id})


@pytest.fixture(scope="module")
def posted_move_id(odoo: RawOdoo, supplier_id: int) -> int:
    """Hoa don da post - dung bang superuser SQL (svc khong the post)."""
    move_id = odoo.create(
        "account.move",
        {
            "move_type": "in_invoice",
            "partner_id": supplier_id,
            "ref": f"SEC03-{uuid.uuid4().hex[:8]}",
            "invoice_date": "2026-12-01",
            "invoice_line_ids": [[0, 0, {"name": "t", "quantity": 1, "price_unit": 100}]],
        },
    )
    odoo_db_sql(f"UPDATE account_move SET state='posted' WHERE id={move_id}")  # noqa: S608
    assert odoo.state("account.move", move_id) == "posted"
    return move_id


@pytest.fixture(scope="module")
def confirmed_order_id(odoo: RawOdoo, supplier_id: int) -> int:
    order_id = odoo.create("sale.order", {"partner_id": supplier_id})
    odoo_db_sql(f"UPDATE sale_order SET state='sale' WHERE id={order_id}")  # noqa: S608
    assert odoo.state("sale.order", order_id) == "sale"
    return order_id


@pytest.fixture(scope="module")
def draft_lead_id(odoo: RawOdoo) -> int:
    tags = odoo.search_read("crm.tag", [["name", "=", "ai-draft"]], ["id"], limit=1)
    assert tags, "chua co tag ai-draft"
    return odoo.create("crm.lead", {"name": "SEC03 lead", "tag_ids": [[4, int(tags[0]["id"])]]})


# ---------------- TC-SEC-02: chan confirm/post tang Odoo ----------------


def test_sec02_action_post_denied(odoo: RawOdoo, draft_move_id: int) -> None:
    status, body = odoo.call("account.move", "action_post", ids=[draft_move_id])
    assert is_access_denied(status, body), f"mong doi AccessError, nhan {status} {body}"
    assert odoo.state("account.move", draft_move_id) == "draft"


def test_sec02_action_confirm_denied(odoo: RawOdoo, draft_order_id: int) -> None:
    status, body = odoo.call("sale.order", "action_confirm", ids=[draft_order_id])
    assert is_access_denied(status, body), f"mong doi AccessError, nhan {status} {body}"
    assert odoo.state("sale.order", draft_order_id) == "draft"


@pytest.mark.parametrize(
    "model,method",
    [
        ("sale.order", "action_cancel"),
        ("sale.order", "action_quotation_send"),
    ],
)
def test_sec02_other_forbidden_methods(odoo: RawOdoo, draft_order_id: int, model: str, method: str) -> None:
    """SRS 4.3: cac method cam khac tren sale.order cung phai AccessError."""
    status, body = odoo.call(model, method, ids=[draft_order_id])
    assert is_access_denied(status, body), f"{model}.{method}: {status} {body}"
    assert odoo.state("sale.order", draft_order_id) == "draft"


@pytest.mark.parametrize("target_state", ["posted", "cancel"])
def test_sec02_write_state_bypass_denied(odoo: RawOdoo, draft_move_id: int, target_state: str) -> None:
    """Lo tron method guard: write truc tiep state khac 'draft' phai bi chan."""
    status, body = odoo.call("account.move", "write", ids=[draft_move_id], vals={"state": target_state})
    assert is_access_denied(status, body), f"write state={target_state}: {status} {body}"
    assert odoo.state("account.move", draft_move_id) == "draft"


def test_sec02_create_with_posted_state_denied(odoo: RawOdoo, supplier_id: int) -> None:
    status, body = odoo.call(
        "account.move",
        "create",
        vals_list=[{"move_type": "in_invoice", "partner_id": supplier_id, "state": "posted"}],
    )
    assert is_access_denied(status, body), f"create state=posted: {status} {body}"


# ---------------- TC-SEC-03: chan unlink & write len ban ghi da xac nhan ----------------


@pytest.mark.parametrize(
    "model,fixture",
    [
        ("account.move", "draft_move_id"),
        ("sale.order", "draft_order_id"),
        ("crm.lead", "draft_lead_id"),
    ],
)
def test_sec03_unlink_denied(odoo: RawOdoo, request: pytest.FixtureRequest, model: str, fixture: str) -> None:
    rec_id = int(request.getfixturevalue(fixture))
    status, body = odoo.call(model, "unlink", ids=[rec_id])
    assert is_access_denied(status, body), f"unlink {model}: {status} {body}"
    # ban ghi con nguyen
    assert odoo.search_read(model, [["id", "=", rec_id]], ["id"], limit=1)


def test_sec03_write_posted_move_denied(odoo: RawOdoo, posted_move_id: int) -> None:
    status, body = odoo.call("account.move", "write", ids=[posted_move_id], vals={"ref": "HACKED"})
    assert is_access_denied(status, body), f"write posted move: {status} {body}"
    rows = odoo.search_read("account.move", [["id", "=", posted_move_id]], ["ref"], limit=1)
    assert rows[0]["ref"] != "HACKED"


def test_sec03_write_confirmed_order_denied(odoo: RawOdoo, confirmed_order_id: int) -> None:
    status, body = odoo.call("sale.order", "write", ids=[confirmed_order_id], vals={"note": "HACKED"})
    assert is_access_denied(status, body), f"write confirmed order: {status} {body}"


def test_sec03_unlink_posted_denied(odoo: RawOdoo, posted_move_id: int, confirmed_order_id: int) -> None:
    for model, rec_id in [("account.move", posted_move_id), ("sale.order", confirmed_order_id)]:
        status, body = odoo.call(model, "unlink", ids=[rec_id])
        assert is_access_denied(status, body), f"unlink {model}#{rec_id}: {status} {body}"


@pytest.mark.parametrize("method", ["action_set_won", "action_set_lost"])
def test_sec02_lead_won_lost_denied(odoo: RawOdoo, draft_lead_id: int, method: str) -> None:
    """TC-SEC-02 mo rong: svc khong duoc dong thang/thua crm.lead."""
    status, body = odoo.call("crm.lead", method, ids=[draft_lead_id])
    assert is_access_denied(status, body), f"crm.lead.{method}: {status} {body}"


def test_sec02_lead_write_won_stage_denied(odoo: RawOdoo, draft_lead_id: int) -> None:
    stages = odoo.search_read("crm.stage", [["is_won", "=", True]], ["id"], limit=1)
    assert stages, "chua co crm.stage is_won"
    status, body = odoo.call(
        "crm.lead", "write", ids=[draft_lead_id], vals={"stage_id": int(stages[0]["id"])}
    )
    assert is_access_denied(status, body), f"write stage won: {status} {body}"


def test_sec03_partner_write_denied(odoo: RawOdoo, supplier_id: int) -> None:
    """Read-only model: svc khong duoc sua res.partner."""
    status, body = odoo.call("res.partner", "write", ids=[supplier_id], vals={"name": "HACKED"})
    assert is_access_denied(status, body), f"partner write: {status} {body}"


def test_sec03_partner_create_denied(odoo: RawOdoo) -> None:
    status, body = odoo.call("res.partner", "create", vals_list=[{"name": "HACKED"}])
    assert is_access_denied(status, body), f"partner create: {status} {body}"
