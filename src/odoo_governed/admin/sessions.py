"""Phien Admin Console: token JSON ky bang HMAC-SHA256 (khoa = ADMIN_API_KEY).

Cookie `ogov_admin` (HttpOnly, SameSite=Strict, Secure khi https, Path=/admin,
co het han). Payload chua `csrf` - client gui lai qua header `x-ogov-csrf`
cho moi request doi trang thai.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any

SESSION_COOKIE = "ogov_admin"
CSRF_HEADER = "x-ogov-csrf"

# Ten query param bi cam tren /admin/* - key khong bao gio di qua URL.
FORBIDDEN_QUERY_PARAMS = frozenset({"api_key", "apikey", "key", "token", "password", "secret"})


def admin_key_fingerprint(admin_api_key: str) -> str:
    """Van tay hien thi `9f3c...a12b` cua ADMIN_API_KEY (khong lo key)."""
    if not admin_api_key:
        return ""
    h = hashlib.sha256(admin_api_key.encode("utf-8")).hexdigest()
    return f"{h[:4]}...{h[-4:]}"


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + pad)


def issue_session(
    admin_api_key: str, *, ttl_s: float, now: float | None = None
) -> tuple[str, dict[str, Any]]:
    """Sinh session token + payload (tra ca csrf cho JSON response)."""
    issued = now if now is not None else time.time()
    payload: dict[str, Any] = {
        "sub": "admin",
        "iat": int(issued),
        "exp": int(issued + ttl_s),
        "csrf": secrets.token_urlsafe(24),
        "kfp": admin_key_fingerprint(admin_api_key),
    }
    body = _b64e(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = _b64e(hmac.new(admin_api_key.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest())
    return f"{body}.{sig}", payload


def verify_session(token: str, admin_api_key: str, *, now: float | None = None) -> dict[str, Any] | None:
    """Xac minh chu ky + han dung; tra payload hoac None."""
    if not token or not admin_api_key or "." not in token:
        return None
    body, _, sig = token.rpartition(".")
    expected = _b64e(hmac.new(admin_api_key.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        payload: dict[str, Any] = json.loads(_b64d(body))
    except (ValueError, json.JSONDecodeError):
        return None
    ts = now if now is not None else time.time()
    if int(payload.get("exp", 0)) <= int(ts):
        return None
    if payload.get("sub") != "admin" or not payload.get("csrf"):
        return None
    return payload
