"""Unit tests cho Json2Transport - contract JSON-2 Odoo 19."""

from __future__ import annotations

import json

import httpx
import pytest

from odoo_governed.adapters.odoo.transport import Json2Transport
from odoo_governed.errors import GovernedError


def _transport(handler, *, retries: int = 2) -> Json2Transport:
    client = httpx.Client(
        base_url="http://odoo.test",
        transport=httpx.MockTransport(handler),
        headers={
            "Authorization": "bearer KEY",
            "X-Odoo-Database": "odoo_sandbox",
            "Content-Type": "application/json",
        },
    )
    return Json2Transport("http://odoo.test", "odoo_sandbox", "KEY", http_client=client, retries=retries)


def test_flat_body_ids_kwargs_context() -> None:
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json=[{"id": 7}])

    t = _transport(handler)
    out = t.call(
        "account.move",
        "read",
        ids=[7],
        kwargs={"fields": ["name"]},
        context={"lang": "vi_VN"},
    )
    assert out == [{"id": 7}]
    assert seen["url"].endswith("/json/2/account.move/read")
    assert seen["body"] == {
        "ids": [7],
        "fields": ["name"],
        "context": {"lang": "vi_VN"},
    }


def test_body_flat_not_args_kwargs() -> None:
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json=[1])

    t = _transport(handler)
    t.call("crm.lead", "create", kwargs={"vals_list": [{"name": "x"}]})
    assert "vals_list" in seen["body"]
    assert "args" not in seen["body"] and "kwargs" not in seen["body"]


def test_retry_only_idempotent() -> None:
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503, json={"name": "x", "message": "down"})

    t = _transport(handler, retries=2)
    with pytest.raises(GovernedError) as ei:
        t.call("res.partner", "search_read", kwargs={"domain": []})
    assert ei.value.code == "ODOO_UNAVAILABLE"
    assert calls["n"] == 3  # 1 + 2 retry vi read idempotent


def test_no_retry_on_create() -> None:
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503, json={"name": "x", "message": "down"})

    t = _transport(handler, retries=2)
    with pytest.raises(GovernedError):
        t.call("account.move", "create", kwargs={"vals_list": [{}]})
    assert calls["n"] == 1  # khong bao gio retry write


def test_error_mapping() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"name": "x", "message": "bad key"})

    with pytest.raises(GovernedError) as ei:
        _transport(handler).call("res.partner", "search_read", kwargs={"domain": []})
    assert ei.value.code == "AUTH_DENIED"


def test_error_403_policy() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"name": "AccessError", "message": "no perm"})

    with pytest.raises(GovernedError) as ei:
        _transport(handler).call("account.move", "unlink", ids=[1])
    assert ei.value.code == "POLICY_VIOLATION"


def test_error_422_validation() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"name": "ValidationError", "message": "bad field"})

    with pytest.raises(GovernedError) as ei:
        _transport(handler).call("res.partner", "create", kwargs={"vals_list": [{}]})
    assert ei.value.code == "VALIDATION_ERROR"


def test_db_name() -> None:
    t = _transport(lambda r: httpx.Response(200, json=[]))
    assert t.db_name() == "odoo_sandbox"
