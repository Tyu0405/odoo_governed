"""Redactor che secret / API key / credential truoc khi ghi audit_logs (FR-MCP-05).

TC-SEC-14b: sanitized_args phai mask sach secret nhung giu trace_id,
caller_id, policy_decision.
"""

from __future__ import annotations

import re
from typing import Any

MASK = "***REDACTED***"

# Ten truong nhay cam (khop khong phan biet hoa thuong, substring match)
SENSITIVE_KEYS = (
    "password",
    "passwd",
    "secret",
    "api_key",
    "apikey",
    "api-key",
    "token",
    "authorization",
    "auth",
    "credential",
    "private_key",
    "access_key",
    "session",
    "cookie",
    "bank_account",
    "card_number",
)

# Pattern gia tri co dang credential pho bien
SECRET_PATTERNS = (
    re.compile(r"ogk_[0-9a-f]{16,}", re.IGNORECASE),  # API key cua service
    re.compile(r"gho_[A-Za-z0-9]{16,}", re.IGNORECASE),  # GitHub OAuth
    re.compile(r"sk-[A-Za-z0-9_\-]{16,}", re.IGNORECASE),  # OpenAI style
    re.compile(r"Bearer\s+[A-Za-z0-9._\-]{16,}", re.IGNORECASE),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)


def _is_sensitive_key(key: str) -> bool:
    k = key.lower()
    return any(s in k for s in SENSITIVE_KEYS)


def redact_value(value: Any) -> Any:
    """Mask mot gia tri don le neu trung pattern secret."""
    if isinstance(value, str):
        for pat in SECRET_PATTERNS:
            if pat.search(value):
                return pat.sub(MASK, value)
        return value
    if isinstance(value, dict):
        return sanitize_args(value)
    if isinstance(value, (list, tuple)):
        return [redact_value(v) for v in value]
    return value


def sanitize_args(args: dict[str, Any]) -> dict[str, Any]:
    """Tra ve ban sao args da mask cac truong nhay cam."""
    out: dict[str, Any] = {}
    for key, value in args.items():
        if _is_sensitive_key(str(key)):
            out[key] = MASK
        else:
            out[key] = redact_value(value)
    return out
