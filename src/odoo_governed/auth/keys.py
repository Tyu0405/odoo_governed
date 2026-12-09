"""Scoped API Key: luu SHA-256 hash, khong bao gio luu plaintext."""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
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
    created_at: datetime | None = None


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

    # ---------- Admin ops (Admin Console) ----------

    def list_keys(self, env: str) -> list[ApiKeyRecord]:
        return sorted(
            (r for r in self._records.values() if r.env == env),
            key=lambda r: r.created_at or datetime.min.replace(tzinfo=UTC),
        )

    def insert_key(self, record: ApiKeyRecord) -> str:
        key_id = record.key_id or f"kid-{secrets.token_hex(8)}"
        self._records[record.key_sha256] = ApiKeyRecord(
            key_id=key_id,
            env=record.env,
            key_sha256=record.key_sha256,
            caller_id=record.caller_id,
            caller_role=record.caller_role,
            is_active=record.is_active,
            expires_at=record.expires_at,
            created_at=record.created_at,
        )
        return key_id

    def revoke_key(self, key_id: str) -> bool:
        for sha, rec in list(self._records.items()):
            if rec.key_id == key_id:
                self._records[sha] = ApiKeyRecord(
                    key_id=rec.key_id,
                    env=rec.env,
                    key_sha256=rec.key_sha256,
                    caller_id=rec.caller_id,
                    caller_role=rec.caller_role,
                    is_active=False,
                    expires_at=rec.expires_at,
                    created_at=rec.created_at,
                )
                return True
        return False
