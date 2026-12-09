"""Map scoped_key_id -> credential Odoo per-user (bang `user_odoo_credentials`).

- Chi luu API key Odoo da ma hoa AES-256-GCM (token gcm1.<b64>) bang
  ADMIN_MASTER_KEY - KHONG BAO GIO luu/hien plaintext (write-only).
- `expires_at` BAT BUOC: API key Odoo khong co han su dung bi tu choi.
- 1 scoped key toi da 1 credential (PK = scoped_key_id); xoay key = upsert
  + `rotated_at`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol


@dataclass(frozen=True)
class UserOdooCredential:
    """1 row `user_odoo_credentials` (migration 0004)."""

    scoped_key_id: str
    env: str
    odoo_login: str
    odoo_uid: int
    api_key_enc: str  # token gcm1.<b64>, khong phai plaintext
    api_key_masked: str
    expires_at: datetime
    created_at: datetime | None = None
    rotated_at: datetime | None = None

    def is_expired(self, now: datetime | None = None) -> bool:
        return self.expires_at <= (now or datetime.now(UTC))


class UserCredentialStore(Protocol):
    """Nguon doc/ghi user_odoo_credentials (Postgres hoac in-memory)."""

    def get(self, scoped_key_id: str, env: str) -> UserOdooCredential | None: ...

    def put(self, record: UserOdooCredential) -> None: ...

    def delete(self, scoped_key_id: str, env: str) -> bool: ...

    def list(self, env: str) -> list[UserOdooCredential]: ...


class InMemoryUserCredentialStore:
    """UserCredentialStore in-memory cho unit test / dev khong DB."""

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str], UserOdooCredential] = {}

    def get(self, scoped_key_id: str, env: str) -> UserOdooCredential | None:
        return self._rows.get((scoped_key_id, env))

    def put(self, record: UserOdooCredential) -> None:
        existing = self._rows.get((record.scoped_key_id, record.env))
        self._rows[(record.scoped_key_id, record.env)] = UserOdooCredential(
            scoped_key_id=record.scoped_key_id,
            env=record.env,
            odoo_login=record.odoo_login,
            odoo_uid=record.odoo_uid,
            api_key_enc=record.api_key_enc,
            api_key_masked=record.api_key_masked,
            expires_at=record.expires_at,
            created_at=(existing.created_at if existing else None) or record.created_at or datetime.now(UTC),
            rotated_at=(datetime.now(UTC) if existing else record.rotated_at),
        )

    def delete(self, scoped_key_id: str, env: str) -> bool:
        return self._rows.pop((scoped_key_id, env), None) is not None

    def list(self, env: str) -> list[UserOdooCredential]:
        return sorted(
            (r for r in self._rows.values() if r.env == env),
            key=lambda r: r.created_at or datetime.min.replace(tzinfo=UTC),
        )
