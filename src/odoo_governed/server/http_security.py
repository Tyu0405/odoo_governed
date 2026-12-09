"""Middleware ASGI cho transport streamable-http (hardening, Phase 3).

- SecurityHeadersMiddleware: gan security header len moi response NGOAI
  `/admin/*` (Admin Console tu quan ly header rieng - worker HOANGDN-229).
- HttpRateLimitMiddleware: sliding window per client IP cho endpoint MCP,
  chong flood truoc khi request toi duoc kernel (kernel da co rate limit
  per caller_id, day la lop tho bao ve transport).

Ca hai deu la ASGI middleware thuan - wrap Starlette app tra ve boi
`FastMCP.streamable_http_app()` khoi can doi code MCP.
"""

from __future__ import annotations

import json
import time
from collections import deque
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
ASGIApp = Callable[
    [Scope, Callable[[], Awaitable[Message]], Callable[[Message], Awaitable[None]]],
    Awaitable[None],
]

# Header bao mat chuan cho HTTP app (chi JSON API - khong can CSP rong).
SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'"),
    (b"cache-control", b"no-store"),
    # Server bind loopback/VPN sau reverse proxy TLS - HSTS vo hai tren HTTP
    # thuan nhung dung khi terminate TLS tai proxy.
    (b"strict-transport-security", b"max-age=31536000; includeSubDomains"),
)

_ADMIN_PREFIX = "/admin"


class SecurityHeadersMiddleware:
    """Gan security header len moi response, tru cac route `/admin/*`."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or str(scope.get("path", "")).startswith(_ADMIN_PREFIX):
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                existing = {k.lower() for k, _ in headers}
                for name, value in SECURITY_HEADERS:
                    if name not in existing:
                        headers.append((name, value))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


class HttpRateLimitMiddleware:
    """Sliding-window rate limit per client IP cho endpoint MCP.

    Chi ap cho `path` (mac dinh /mcp): healthcheck `/healthz` khong bi
    dem de Docker healthcheck khong bao gio bi chan. Qua han -> 429
    JSON + Retry-After, khong chuyen request xuong app (fail-closed).
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        rpm: int = 240,
        path: str = "/mcp",
        clock: Callable[[], float] = time.monotonic,
        max_clients: int = 10_000,
    ) -> None:
        self.app = app
        self._rpm = max(1, rpm)
        self._path = path
        self._clock = clock
        self._max_clients = max(1, max_clients)
        self._hits: dict[str, deque[float]] = {}

    def _sweep(self, now: float) -> None:
        """Don client het window - _hits khong duoc tang vo han (RAM)."""
        stale = [c for c, w in self._hits.items() if not w or now - w[-1] >= 60.0]
        for c in stale:
            del self._hits[c]

    def _allowed(self, client: str) -> bool:
        now = self._clock()
        if len(self._hits) >= self._max_clients:
            self._sweep(now)
        window = self._hits.get(client)
        if window is None:
            if len(self._hits) >= self._max_clients:
                # Bang day sau khi sweep: fail-closed cho client moi (thua huong
                # lock-out tam thoi con hon cho _hits phinh vo han).
                return False
            window = self._hits[client] = deque()
        while window and now - window[0] >= 60.0:
            window.popleft()
        if len(window) >= self._rpm:
            return False
        window.append(now)
        return True

    async def __call__(self, scope: Scope, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or str(scope.get("path", "")) != self._path:
            await self.app(scope, receive, send)
            return
        client = (scope.get("client") or ("unknown", 0))[0]
        if self._allowed(client):
            await self.app(scope, receive, send)
            return
        body = json.dumps({"error": "rate_limited", "retry_after_s": 60}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 429,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"retry-after", b"60"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


def apply_http_hardening(app: ASGIApp, *, rpm: int, mcp_path: str) -> ASGIApp:
    """Boc app: rate limit ben trong, security headers ngoai cung (ke ca 429)."""
    return SecurityHeadersMiddleware(HttpRateLimitMiddleware(app, rpm=rpm, path=mcp_path))
