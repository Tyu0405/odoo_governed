"""AuthProvider: api key -> CallerContext. Key sai/het han/sai env -> AUTH_DENIED."""

from __future__ import annotations

import hmac
from datetime import UTC, datetime
from typing import Protocol

from odoo_governed.auth.context import CallerContext
from odoo_governed.auth.keys import KeyStore, hash_api_key
from odoo_governed.errors import ErrorCode, GovernedError


class AuthProvider(Protocol):
    """Truu tuong hoa xac thuc de Phase sau nang len OAuth 2.1/OIDC."""

    def resolve(self, presented_key: str, expected_env: str) -> CallerContext:
        """Xac thuc key, tra CallerContext hoac raise AUTH_DENIED."""
        ...


class ApiKeyAuthProvider:
    """Xac thuc Scoped API Key (SHA-256 hash) + Admin API Key tach rieng."""

    def __init__(self, key_store: KeyStore, *, admin_api_key: str = "") -> None:
        self._store = key_store
        self._admin_api_key = admin_api_key

    def resolve(self, presented_key: str, expected_env: str) -> CallerContext:
        if not presented_key:
            raise GovernedError(ErrorCode.AUTH_DENIED, "Thieu API key")

        # Admin key tach rieng cho thao tac kill switch / audit export.
        if self._admin_api_key and hmac.compare_digest(presented_key, self._admin_api_key):
            return CallerContext(
                caller_id="admin-cli",
                role="admin",
                env=expected_env,
                scopes=frozenset({"*"}),
                is_admin=True,
            )

        record = self._store.lookup(hash_api_key(presented_key))
        if record is None:
            raise GovernedError(ErrorCode.AUTH_DENIED, "API key khong hop le")
        if not record.is_active:
            raise GovernedError(ErrorCode.AUTH_DENIED, "API key da bi revoke")
        if record.expires_at is not None and record.expires_at <= datetime.now(UTC):
            raise GovernedError(ErrorCode.AUTH_DENIED, "API key da het han")
        if record.env != expected_env:
            raise GovernedError(ErrorCode.AUTH_DENIED, "API key thuoc moi truong khac")

        return CallerContext(
            caller_id=record.caller_id,
            role=record.caller_role,
            env=record.env,
            scopes=frozenset(),
            key_id=record.key_id,
        )
