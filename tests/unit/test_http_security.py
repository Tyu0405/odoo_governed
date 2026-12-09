"""Unit test middleware hardening HTTP (Phase 3).

- SecurityHeadersMiddleware: moi response ngoai `/admin/*` co security headers.
- HttpRateLimitMiddleware: sliding window per IP tren path MCP -> 429.
"""

from __future__ import annotations

import asyncio
import json

from odoo_governed.server.http_security import (
    SECURITY_HEADERS,
    HttpRateLimitMiddleware,
    SecurityHeadersMiddleware,
    apply_http_hardening,
)


async def _ok_app(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"{}"})


def _call(app, path="/mcp", client=("10.0.0.1", 1234)):
    messages = []

    async def _run():
        scope = {
            "type": "http",
            "method": "POST",
            "path": path,
            "client": client,
            "headers": [],
        }

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            messages.append(message)

        await app(scope, receive, send)

    asyncio.run(_run())
    start = next(m for m in messages if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    return start["status"], dict(start["headers"]), body


def test_security_headers_on_mcp_response() -> None:
    status, headers, _ = _call(SecurityHeadersMiddleware(_ok_app))
    assert status == 200
    for name, value in SECURITY_HEADERS:
        assert headers[name] == value


def test_security_headers_skip_admin() -> None:
    _, headers, _ = _call(SecurityHeadersMiddleware(_ok_app), path="/admin/api/status")
    assert b"x-frame-options" not in headers
    assert b"content-security-policy" not in headers


def test_rate_limit_blocks_after_rpm() -> None:
    app = HttpRateLimitMiddleware(_ok_app, rpm=3)
    for _ in range(3):
        status, _, _ = _call(app)
        assert status == 200
    status, headers, body = _call(app)
    assert status == 429
    assert headers[b"retry-after"] == b"60"
    assert json.loads(body)["error"] == "rate_limited"


def test_rate_limit_only_applies_to_mcp_path() -> None:
    app = HttpRateLimitMiddleware(_ok_app, rpm=1)
    _call(app)  # het quota
    status, _, _ = _call(app, path="/healthz")
    assert status == 200, "healthz khong bi rate limit (Docker healthcheck)"


def test_rate_limit_per_client_ip() -> None:
    app = HttpRateLimitMiddleware(_ok_app, rpm=1)
    _call(app, client=("10.0.0.1", 1))
    assert _call(app, client=("10.0.0.1", 2))[0] == 429
    assert _call(app, client=("10.0.0.2", 1))[0] == 200


def test_rate_limit_window_slides() -> None:
    clock = [1000.0]
    app = HttpRateLimitMiddleware(_ok_app, rpm=1, clock=lambda: clock[0])
    _call(app)
    assert _call(app)[0] == 429
    clock[0] += 61.0
    assert _call(app)[0] == 200


def test_rate_limit_sweeps_stale_clients() -> None:
    clock = [1000.0]
    app = HttpRateLimitMiddleware(_ok_app, rpm=5, max_clients=2, clock=lambda: clock[0])
    _call(app, client=("10.0.0.1", 1))
    _call(app, client=("10.0.0.2", 1))
    clock[0] += 61.0  # ca 2 client het window -> sweep giai phong cho
    assert _call(app, client=("10.0.0.3", 1))[0] == 200


def test_rate_limit_fail_closed_when_table_full() -> None:
    app = HttpRateLimitMiddleware(_ok_app, rpm=5, max_clients=2)
    _call(app, client=("10.0.0.1", 1))
    _call(app, client=("10.0.0.2", 1))
    # Client moi khi bang day (chua het window) -> 429 thay vi phinh RAM.
    assert _call(app, client=("10.0.0.3", 1))[0] == 429
    # Client cu van hoat dong binh thuong.
    assert _call(app, client=("10.0.0.1", 2))[0] == 200


def test_apply_http_hardening_headers_on_429() -> None:
    app = apply_http_hardening(_ok_app, rpm=1, mcp_path="/mcp")
    _call(app)
    status, headers, _ = _call(app)
    assert status == 429
    assert headers[b"x-frame-options"] == b"DENY"
