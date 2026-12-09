"""Xac thuc server-to-server cho /admin/api/* (HOANGDN-235).

- `Authorization: Bearer <ADMIN_API_KEY>` tren moi request; server so sanh
  bang hmac.compare_digest (phia http.py).
- `X-Governed-Actor: <login>` bat buoc: login cua user Odoo dang thao tac,
  validate do dai + ky tu, ghi vao audit_logs.
- API key tuyet doi cam qua URL query.
- AuthRateLimiter: sliding-window per IP cho lan xac thuc that bai
  (dung chung voi login /chat).
"""

from __future__ import annotations

import hashlib
import re
import time
from collections import deque
from collections.abc import Callable

from starlette.requests import Request

ACTOR_HEADER = "x-governed-actor"

# Ten query param bi cam tren /admin/* - key khong bao gio di qua URL.
FORBIDDEN_QUERY_PARAMS = frozenset({"api_key", "apikey", "key", "token", "password", "secret"})

# Login Odoo (username hoac email): bat dau bang chu/so, toi da 64 ky tu.
_ACTOR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@+-]{0,63}$")

AUTH_RATE_MAX = 5
AUTH_RATE_WINDOW_S = 60.0


def admin_key_fingerprint(admin_api_key: str) -> str:
    """Van tay hien thi `9f3c...a12b` cua ADMIN_API_KEY (khong lo key)."""
    if not admin_api_key:
        return ""
    h = hashlib.sha256(admin_api_key.encode("utf-8")).hexdigest()
    return f"{h[:4]}...{h[-4:]}"


def bearer_token(request: Request) -> str:
    """Tach token trong `Authorization: Bearer <key>`; rong khi thieu/sai dang."""
    raw = request.headers.get("authorization", "").strip()
    scheme, _, token = raw.partition(" ")
    if scheme.lower() != "bearer":
        return ""
    return token.strip()


def parse_actor(request: Request) -> str | None:
    """Tra login hop le trong X-Governed-Actor; None khi thieu/sai ky tu."""
    raw = request.headers.get(ACTOR_HEADER, "").strip()
    return raw if _ACTOR_RE.match(raw) else None


class AuthRateLimiter:
    """Sliding-window limiter in-memory per IP cho lan xac thuc that bai."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._clock = clock
        self._last_sweep = clock()

    def allow(self, ip: str) -> bool:
        now = self._clock()
        self._sweep(now)
        window = self._hits.setdefault(ip, deque())
        while window and now - window[0] >= AUTH_RATE_WINDOW_S:
            window.popleft()
        if len(window) >= AUTH_RATE_MAX:
            return False
        window.append(now)
        return True

    def _sweep(self, now: float) -> None:
        """Don IP het hit trong window - tranh _hits phinh vo han."""
        if now - self._last_sweep < AUTH_RATE_WINDOW_S:
            return
        self._last_sweep = now
        for ip in [k for k, w in self._hits.items() if not w or now - w[-1] >= AUTH_RATE_WINDOW_S]:
            del self._hits[ip]
