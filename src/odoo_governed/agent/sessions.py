"""Phien chat: scoped key -> cookie opaque + CSRF.

Tai su dung pattern Admin Console (token HMAC-signed tu admin.sessions) nhung
tach rieng: cookie `ogov_chat`, path /chat, user thuong KHONG co quyen /admin.

Scoped key plaintext KHONG luu dang ro: ma hoa AES-256-GCM bang
ADMIN_MASTER_KEY trong chat_sessions; moi request chat giai ma lai de lam
Bearer cho MCP calls (dung co che encrypt_secret/decrypt_secret san co).
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from odoo_governed.admin.crypto import decrypt_secret, encrypt_secret
from odoo_governed.errors import ErrorCode, GovernedError

CHAT_COOKIE = "ogov_chat"
DEFAULT_CHAT_TTL_S = 8 * 3600


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ChatSessionRecord:
    """Mot dong chat_sessions (DB hoac in-memory)."""

    token_sha256: str
    env: str
    scoped_key_id: str
    caller_id: str
    scoped_key_enc: str
    csrf: str
    expires_at: datetime
    created_at: datetime


@dataclass(frozen=True)
class ResolvedChatSession:
    """Session da xac thuc: scoped key plaintext de lam Bearer MCP."""

    scoped_key: str
    scoped_key_id: str
    caller_id: str
    csrf: str
    expires_at: datetime


class ChatSessionStore(Protocol):
    """Store cho chat_sessions (Postgres hoac in-memory)."""

    def create(self, record: ChatSessionRecord) -> None: ...

    def get(self, token_sha256: str) -> ChatSessionRecord | None: ...

    def touch(self, token_sha256: str) -> None: ...

    def delete(self, token_sha256: str) -> None: ...

    def sweep_expired(self, now: datetime) -> int: ...


class InMemoryChatSessionStore:
    """ChatSessionStore in-memory cho test/sandbox khong DB."""

    def __init__(self) -> None:
        self._rows: dict[str, ChatSessionRecord] = {}

    def create(self, record: ChatSessionRecord) -> None:
        self._rows[record.token_sha256] = record

    def get(self, token_sha256: str) -> ChatSessionRecord | None:
        return self._rows.get(token_sha256)

    def touch(self, token_sha256: str) -> None:
        rec = self._rows.get(token_sha256)
        if rec is not None:
            self._rows[token_sha256] = ChatSessionRecord(
                token_sha256=rec.token_sha256,
                env=rec.env,
                scoped_key_id=rec.scoped_key_id,
                caller_id=rec.caller_id,
                scoped_key_enc=rec.scoped_key_enc,
                csrf=rec.csrf,
                expires_at=rec.expires_at,
                created_at=rec.created_at,
            )

    def delete(self, token_sha256: str) -> None:
        self._rows.pop(token_sha256, None)

    def sweep_expired(self, now: datetime) -> int:
        expired = [k for k, r in self._rows.items() if r.expires_at <= now]
        for k in expired:
            del self._rows[k]
        return len(expired)


class ChatSessionManager:
    """Phat hanh/xac thuc phien chat.

    Token: `ogc_<secrets.token_urlsafe(32)>` - cookie value; DB chi luu
    sha256(token). CSRF: token ngau nhien doc lap, tra ve client 1 lan khi
    login, client gui lai qua header `x-ogov-chat-csrf`.
    """

    def __init__(
        self,
        *,
        store: ChatSessionStore,
        master_key: str,
        ttl_s: int = DEFAULT_CHAT_TTL_S,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not master_key:
            raise GovernedError(
                ErrorCode.VALIDATION_ERROR,
                "Chat session can ADMIN_MASTER_KEY de ma hoa scoped key",
            )
        self._store = store
        self._master = master_key
        self._ttl_s = ttl_s
        self._now = clock or (lambda: datetime.now(UTC))

    def login(
        self,
        *,
        env: str,
        scoped_key_id: str,
        caller_id: str,
        scoped_key_plaintext: str,
    ) -> tuple[str, str, datetime]:
        """Tao session -> (token cookie, csrf, expires_at)."""
        token = "ogc_" + secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        expires_at = self._now() + timedelta(seconds=self._ttl_s)
        self._store.sweep_expired(self._now())
        self._store.create(
            ChatSessionRecord(
                token_sha256=_sha256(token),
                env=env,
                scoped_key_id=scoped_key_id,
                caller_id=caller_id,
                scoped_key_enc=encrypt_secret(self._master, scoped_key_plaintext),
                csrf=csrf,
                expires_at=expires_at,
                created_at=self._now(),
            )
        )
        return token, csrf, expires_at

    def resolve(self, token: str) -> ResolvedChatSession | None:
        """Token cookie -> session; None neu khong ton tai/het han."""
        if not token:
            return None
        rec = self._store.get(_sha256(token))
        if rec is None or rec.expires_at <= self._now():
            return None
        scoped_key = decrypt_secret(self._master, rec.scoped_key_enc)
        self._store.touch(rec.token_sha256)
        return ResolvedChatSession(
            scoped_key=scoped_key,
            scoped_key_id=rec.scoped_key_id,
            caller_id=rec.caller_id,
            csrf=rec.csrf,
            expires_at=rec.expires_at,
        )

    def peek_csrf(self, token: str) -> str | None:
        """Lay csrf cua session (khong giai ma key - dung cho check nhanh)."""
        rec = self._store.get(_sha256(token)) if token else None
        if rec is None or rec.expires_at <= self._now():
            return None
        return rec.csrf

    def logout(self, token: str) -> None:
        if token:
            self._store.delete(_sha256(token))


def cookie_max_age(ttl_s: int) -> int:
    return ttl_s


def cookie_is_secure(env: str) -> bool:
    """Secure=True o prod (HTTPS); sandbox/dev cho phep http://localhost."""
    return env == "prod"


def safe_filename(name: str) -> str:
    """Normalize filename receipt tu client."""
    base = (name or "receipt").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    return base[:128] or "receipt"
