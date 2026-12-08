"""Scoped API Key: luu SHA-256 hash, khong bao gio luu plaintext."""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


def hash_api_key(plaintext_key: str) -> str:
    """SHA-256 hex cua API key plaintext."""
    return hashlib.sha256(plaintext_key.encode("utf-8")).hexdigest()


def generate_api_key() -> str:
    """Sinh API key moi dang `ogk_<hex>`; chi tra ve 1 lan, he thong chi luu hash."""
    return "ogk_" + secrets.token_hex(24)


@dataclass(frozen=True)
class ApiKeyRecord:
    """Ban ghi API key trong bang `api_keys` (hash only)."""

    key_id: str
    env: str
    key_sha256: str
    caller_id: str
    caller_role: str
    is_active: bool = True
    expires_at: datetime | None = None


class KeyStore(Protocol):
    """Nguon tra cuu ApiKeyRecord theo hash (bang api_keys trong PG hoac in-memory)."""

    def lookup(self, key_sha256: str) -> ApiKeyRecord | None:
        """Tra ve record theo hash, None neu khong ton tai."""
        ...


class InMemoryKeyStore:
    """KeyStore in-memory cho unit test va dev sandbox (khong dung plaintext)."""

    def __init__(self, records: list[ApiKeyRecord] | None = None) -> None:
        self._records: dict[str, ApiKeyRecord] = {r.key_sha256: r for r in records or []}

    def add(self, plaintext_key: str, record: ApiKeyRecord) -> None:
        """Dang ky key bang plaintext (se duoc hash truoc khi luu)."""
        assert record.key_sha256 == hash_api_key(plaintext_key)
        self._records[record.key_sha256] = record

    def lookup(self, key_sha256: str) -> ApiKeyRecord | None:
        return self._records.get(key_sha256)
