"""Unit test mini domain evaluator + filter_domains cua FakeOdooTransport."""

from __future__ import annotations

from odoo_governed.adapters.odoo.client import FakeOdooTransport, eval_domain


def test_eval_domain_leaf_ops() -> None:
    row = {"name": "NCC Demo", "vat": "SBVN00000101", "partner_id": [101, "X"], "qty": 7}
    assert eval_domain(row, [["vat", "=", "SBVN00000101"]])
    assert eval_domain(row, [["vat", "!=", "SBVN00000102"]])
    assert eval_domain(row, [["vat", "=ilike", "sbvn00000101"]])  # equality, CI
    assert eval_domain(row, [["name", "ilike", "demo"]])  # substring, CI
    assert not eval_domain(row, [["name", "ilike", "khac"]])
    assert eval_domain(row, [["partner_id", "=", 101]])  # many2one unwrap
    assert eval_domain(row, [["qty", ">", 5], ["qty", "<=", 7]])
    assert eval_domain(row, [["id", "in", [1, 2]]]) is False
    assert eval_domain(row, [["vat", "in", ["A", "SBVN00000101"]]])


def test_eval_domain_prefix_notation() -> None:
    row = {"a": 1, "b": 2, "c": 3}
    assert eval_domain(row, ["|", ["a", "=", 1], ["a", "=", 9]])
    assert eval_domain(row, ["|", ["a", "=", 9], "&", ["b", "=", 2], ["c", "=", 3]])
    assert eval_domain(row, ["!", ["a", "=", 9]])
    assert not eval_domain(row, [["a", "=", 1], ["b", "=", 9]])  # implicit AND


def test_transport_search_read_filters_and_projects() -> None:
    t = FakeOdooTransport(
        {
            "res.partner": [
                {"id": 1, "name": "A", "vat": "SBVN1", "secret": "x"},
                {"id": 2, "name": "B", "vat": "SBVN2", "secret": "y"},
            ]
        },
        filter_domains=True,
    )
    rows = t.call(
        "res.partner",
        "search_read",
        kwargs={"domain": [["vat", "=", "SBVN2"]], "fields": ["id", "name"]},
    )
    assert rows == [{"id": 2, "name": "B"}]


def test_transport_create_appends_and_read_by_ids() -> None:
    t = FakeOdooTransport({"account.move": []}, filter_domains=True)
    new_id = t.call(
        "account.move",
        "create",
        kwargs={"vals_list": [{"ref": "X1", "partner_id": 101, "move_type": "in_invoice"}]},
    )[0]
    rows = t.call("account.move", "read", ids=[new_id])
    assert len(rows) == 1 and rows[0]["ref"] == "X1" and rows[0]["state"] == "draft"
    # search_read thay row moi -> duplicate-check hoat dong nhu Odoo that.
    dups = t.call(
        "account.move",
        "search_read",
        kwargs={"domain": [["move_type", "=", "in_invoice"], ["ref", "=", "X1"]]},
    )
    assert len(dups) == 1


def test_transport_search_count() -> None:
    t = FakeOdooTransport(
        {
            "product.product": [
                {"id": 1, "default_code": "SKU-101"},
                {"id": 2, "default_code": "SKU-102"},
            ]
        },
        filter_domains=True,
    )
    n = t.call("product.product", "search_count", kwargs={"domain": [["default_code", "ilike", "SKU-1"]]})
    assert n == 2


def test_transport_legacy_mode_keeps_passthrough() -> None:
    fixtures = {"res.partner": [{"id": 1}]}
    t = FakeOdooTransport(fixtures)
    rows = t.call("res.partner", "search_read", kwargs={"domain": [["id", "=", 999]]})
    assert rows == [{"id": 1}], "che do mac dinh bo qua domain nhu cu"
