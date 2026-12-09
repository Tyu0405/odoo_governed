"""Unit test AuthProvider: AUTH_DENIED cac truong hop (FR-MCP-02)."""

from __future__ import annotations

import pytest

from odoo_governed.auth.provider import ApiKeyAuthProvider
from odoo_governed.errors import GovernedError
from tests.conftest import (
    KEY_FINANCE,
    KEY_PROD,
    KEY_SALES,
)


def test_valid_key_resolves(key_store) -> None:
    ctx = ApiKeyAuthProvider(key_store).resolve(KEY_FINANCE, "sandbox")
    assert ctx.caller_id == "acct-1" and ctx.role == "finance" and ctx.env == "sandbox"


@pytest.mark.parametrize("bad", ["", "sai-key", "ogk_khong_ton_tai_123456"])
def test_invalid_keys_denied(key_store, bad: str) -> None:
    with pytest.raises(GovernedError) as exc:
        ApiKeyAuthProvider(key_store).resolve(bad, "sandbox")
    assert exc.value.code == "AUTH_DENIED"


def test_wrong_env_key_denied(key_store) -> None:
    with pytest.raises(GovernedError):
        ApiKeyAuthProvider(key_store).resolve(KEY_PROD, "sandbox")


def test_expired_key_denied(key_store) -> None:
    from datetime import UTC, datetime

    from odoo_governed.auth.keys import ApiKeyRecord, hash_api_key

    key = "ogk_expired_key_000001"
    key_store.add(
        key,
        ApiKeyRecord(
            key_id="kid-x",
            env="sandbox",
            key_sha256=hash_api_key(key),
            caller_id="old",
            caller_role="sales",
            expires_at=datetime(2020, 1, 1, tzinfo=UTC),
        ),
    )
    with pytest.raises(GovernedError):
        ApiKeyAuthProvider(key_store).resolve(key, "sandbox")


def test_revoked_key_denied(key_store) -> None:
    from odoo_governed.auth.keys import ApiKeyRecord, hash_api_key

    key = "ogk_revoked_key_00001"
    key_store.add(
        key,
        ApiKeyRecord(
            key_id="kid-r",
            env="sandbox",
            key_sha256=hash_api_key(key),
            caller_id="rv",
            caller_role="sales",
            is_active=False,
        ),
    )
    with pytest.raises(GovernedError):
        ApiKeyAuthProvider(key_store).resolve(key, "sandbox")


def test_admin_key_separate(key_store, settings) -> None:
    """Admin key tach rieng -> CallerContext admin + is_admin."""
    ctx = ApiKeyAuthProvider(key_store, admin_api_key=settings.admin_api_key.get_secret_value()).resolve(
        settings.admin_api_key.get_secret_value(), "sandbox"
    )
    assert ctx.role == "admin" and ctx.is_admin


def test_sales_key_is_not_admin(key_store) -> None:
    ctx = ApiKeyAuthProvider(key_store).resolve(KEY_SALES, "sandbox")
    assert not ctx.is_admin
