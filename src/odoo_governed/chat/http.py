"""Dang ky route trang chat `/chat/*` len FastMCP app.

Bao mat bat buoc (giong Admin Console):
- Dang nhap bang scoped key qua POST JSON; cam key qua URL query.
- Cookie `ogov_chat` HttpOnly + SameSite=Strict + Secure(HTTPS), path=/chat.
- Moi request doi trang thai bat buoc header `x-ogov-chat-csrf` + cung origin.
- CSP chat + security headers tren moi response /chat/*.
- Rate limit login (5/60s per IP).
- Scoped key role `personal_finance` moi duoc dang nhap; user chat KHONG co
  quyen /admin (session khac co che hoan toan).
"""

from __future__ import annotations

import base64
import binascii
import hmac
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from mcp.server.fastmcp import FastMCP
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response

from odoo_governed.admin.http import _LoginRateLimiter
from odoo_governed.admin.sessions import FORBIDDEN_QUERY_PARAMS
from odoo_governed.agent.receipts import ReceiptInput
from odoo_governed.agent.service import AgentService
from odoo_governed.agent.sessions import (
    CHAT_COOKIE,
    ChatSessionManager,
    ResolvedChatSession,
    safe_filename,
)
from odoo_governed.auth.keys import hash_api_key
from odoo_governed.config import Settings
from odoo_governed.errors import ErrorCode, GovernedError

WEB_DIR = Path(__file__).resolve().parent / "web"

CSRF_HEADER = "x-ogov-chat-csrf"

_SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data:; font-src 'self'; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}

_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}

_MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
_PUBLIC_ASSETS = {"chat-login.js", "chat.css"}
_MAX_MESSAGE_CHARS = 4000

_ERROR_STATUS = {
    ErrorCode.VALIDATION_ERROR: 400,
    ErrorCode.AUTH_DENIED: 401,
    ErrorCode.RBAC_FORBIDDEN: 403,
    ErrorCode.POLICY_VIOLATION: 403,
    ErrorCode.EXTRACTOR_UNAVAILABLE: 503,
    ErrorCode.ODOO_UNAVAILABLE: 503,
    ErrorCode.INTERNAL_ERROR: 500,
}

# Role duoc dang nhap trang chat so thu chi.
CHAT_ROLES = frozenset({"personal_finance"})


def _secure(resp: Response) -> Response:
    for k, v in _SECURITY_HEADERS.items():
        resp.headers[k] = v
    return resp


def _json(payload: dict[str, Any], status: int = 200) -> JSONResponse:
    resp = JSONResponse(payload, status_code=status)
    _secure(resp)
    return resp


def _error(code: str, message: str, status: int) -> JSONResponse:
    return _json({"ok": False, "error": {"code": code, "message": message}}, status)


def _governed_error(exc: GovernedError) -> JSONResponse:
    return _error(exc.code, exc.message, _ERROR_STATUS.get(exc.code, 400))


def register_chat_routes(
    mcp: FastMCP,
    *,
    service: AgentService,
    sessions: ChatSessionManager,
    settings: Settings,
) -> None:
    """Gan toan bo route /chat/* vao FastMCP app (custom_route)."""
    limiter = _LoginRateLimiter()
    static_files = {p.name for p in WEB_DIR.iterdir() if p.is_file()} if WEB_DIR.is_dir() else set()

    def _reject_query_key(request: Request) -> JSONResponse | None:
        if FORBIDDEN_QUERY_PARAMS & set(request.query_params):
            return _error(
                ErrorCode.VALIDATION_ERROR,
                "API key qua URL query bi cam - dung POST /chat/api/login",
                400,
            )
        return None

    def _check_origin(request: Request) -> JSONResponse | None:
        origin = request.headers.get("origin")
        if not origin:
            return None
        host = urlparse(origin).netloc or origin
        if host != request.headers.get("host", ""):
            return _error(ErrorCode.POLICY_VIOLATION, "Origin khong cung host (CORS deny)", 403)
        return None

    def _session(request: Request) -> ResolvedChatSession | None:
        return sessions.resolve(request.cookies.get(CHAT_COOKIE, ""))

    def _guard(request: Request) -> tuple[ResolvedChatSession | None, JSONResponse | None]:
        """Session chat + CSRF + origin; tra (session, error)."""
        if err := _reject_query_key(request):
            return None, err
        session = _session(request)
        if session is None:
            return None, _error(ErrorCode.AUTH_DENIED, "Chua dang nhap trang chat", 401)
        if request.method in _MUTATING:
            if err := _check_origin(request):
                return None, err
            csrf = request.headers.get(CSRF_HEADER, "")
            if not csrf or not hmac.compare_digest(csrf, session.csrf):
                return None, _error("CSRF_FAILED", "Thieu/sai CSRF token", 403)
        return session, None

    async def _html(name: str) -> Response:
        path = WEB_DIR / name
        data = await run_in_threadpool(path.read_bytes)
        return _secure(Response(data, media_type=_CONTENT_TYPES[".html"]))

    # ---------- Pages ----------

    @mcp.custom_route("/chat/login", methods=["GET"], include_in_schema=False)
    async def chat_login_page(request: Request) -> Response:
        if err := _reject_query_key(request):
            return err
        if _session(request) is not None:
            return _secure(RedirectResponse("/chat/"))
        return await _html("login.html")

    @mcp.custom_route("/chat", methods=["GET"], include_in_schema=False)
    @mcp.custom_route("/chat/", methods=["GET"], include_in_schema=False)
    async def chat_index(request: Request) -> Response:
        if err := _reject_query_key(request):
            return err
        if _session(request) is None:
            return _secure(RedirectResponse("/chat/login"))
        return await _html("index.html")

    @mcp.custom_route("/chat/static/{name}", methods=["GET"], include_in_schema=False)
    async def chat_static(request: Request) -> Response:
        if err := _reject_query_key(request):
            return err
        name = str(request.path_params["name"])
        if name not in static_files:
            return _error("NOT_FOUND", "asset khong ton tai", 404)
        if name not in _PUBLIC_ASSETS and _session(request) is None:
            return _error(ErrorCode.AUTH_DENIED, "Chua dang nhap", 401)
        path = WEB_DIR / name
        data = await run_in_threadpool(path.read_bytes)
        return _secure(Response(data, media_type=_CONTENT_TYPES.get(path.suffix, "application/octet-stream")))

    # ---------- Auth ----------

    @mcp.custom_route("/chat/api/login", methods=["POST"], include_in_schema=False)
    async def chat_login(request: Request) -> Response:
        if err := _reject_query_key(request):
            return err
        ip = request.client.host if request.client else "unknown"
        if not limiter.allow(ip):
            return _error("RATE_LIMITED", "Qua nhieu lan dang nhap - thu lai sau", 429)
        try:
            body = await request.json()
        except ValueError:
            body = {}
        presented = str((body or {}).get("api_key", ""))
        record = key_store_lookup(presented) if presented else None
        if (
            record is None
            or not record.is_active
            or record.caller_role not in CHAT_ROLES
            or record.env != settings.app_env
            or (record.expires_at is not None and record.expires_at <= datetime.now(UTC))
        ):
            await run_in_threadpool(
                service.record_login, caller_id="", ok=False, detail="scoped key sai/thieu"
            )
            return _error(ErrorCode.AUTH_DENIED, "Scoped key khong dung hoac het han", 401)
        token, csrf, expires_at = await run_in_threadpool(
            sessions.login,
            env=settings.app_env,
            scoped_key_id=record.key_id,
            caller_id=record.caller_id,
            scoped_key_plaintext=presented,
        )
        await run_in_threadpool(service.record_login, caller_id=record.caller_id, ok=True)
        resp = _json(
            {
                "ok": True,
                "csrf": csrf,
                "caller_id": record.caller_id,
                "expires_at": expires_at.isoformat(),
            }
        )
        resp.set_cookie(
            CHAT_COOKIE,
            token,
            max_age=int(settings.chat_session_ttl_s),
            path="/chat",
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
        )
        return resp

    @mcp.custom_route("/chat/api/logout", methods=["POST"], include_in_schema=False)
    async def chat_logout(request: Request) -> Response:
        session, err = _guard(request)
        if err or session is None:
            return err or _error(ErrorCode.AUTH_DENIED, "Chua dang nhap", 401)
        await run_in_threadpool(sessions.logout, request.cookies.get(CHAT_COOKIE, ""))
        await run_in_threadpool(service.record_logout, caller_id=session.caller_id)
        resp = _json({"ok": True})
        resp.delete_cookie(CHAT_COOKIE, path="/chat")
        return resp

    @mcp.custom_route("/chat/api/session", methods=["GET"], include_in_schema=False)
    async def chat_session_info(request: Request) -> Response:
        session, err = _guard(request)
        if err or session is None:
            return err or _error(ErrorCode.AUTH_DENIED, "Chua dang nhap", 401)
        return _json(
            {
                "ok": True,
                "csrf": session.csrf,
                "caller_id": session.caller_id,
                "expires_at": session.expires_at.isoformat(),
            }
        )

    # ---------- API ----------

    @mcp.custom_route("/chat/api/threads", methods=["GET"], include_in_schema=False)
    async def api_threads(request: Request) -> Response:
        session, err = _guard(request)
        if err or session is None:
            return err or _error(ErrorCode.AUTH_DENIED, "Chua dang nhap", 401)
        return _json({"ok": True, "data": {"threads": service.list_threads(session)}})

    @mcp.custom_route("/chat/api/history", methods=["GET"], include_in_schema=False)
    async def api_history(request: Request) -> Response:
        session, err = _guard(request)
        if err or session is None:
            return err or _error(ErrorCode.AUTH_DENIED, "Chua dang nhap", 401)
        slug = str(request.query_params.get("thread") or "default")
        try:
            return _json(
                {"ok": True, "data": await run_in_threadpool(service.history, session, thread_slug=slug)}
            )
        except GovernedError as exc:
            return _governed_error(exc)

    @mcp.custom_route("/chat/api/message", methods=["POST"], include_in_schema=False)
    async def api_message(request: Request) -> Response:
        session, err = _guard(request)
        if err or session is None:
            return err or _error(ErrorCode.AUTH_DENIED, "Chua dang nhap", 401)
        try:
            body = await request.json()
        except ValueError:
            return _error(ErrorCode.VALIDATION_ERROR, "body phai la JSON", 400)
        if not isinstance(body, dict):
            return _error(ErrorCode.VALIDATION_ERROR, "body phai la JSON object", 400)
        message = str(body.get("message") or "")[:_MAX_MESSAGE_CHARS]
        slug = str(body.get("thread") or "default")[:64]
        try:
            receipt = _parse_receipt(body.get("receipt"), settings.max_document_bytes)
        except GovernedError as exc:
            return _governed_error(exc)
        try:
            result = await run_in_threadpool(
                service.chat, session, message, thread_slug=slug, receipt=receipt
            )
            return _json({"ok": True, "data": _result_payload(result)})
        except GovernedError as exc:
            return _governed_error(exc)

    @mcp.custom_route("/chat/api/confirm", methods=["POST"], include_in_schema=False)
    async def api_confirm(request: Request) -> Response:
        session, err = _guard(request)
        if err or session is None:
            return err or _error(ErrorCode.AUTH_DENIED, "Chua dang nhap", 401)
        try:
            body = await request.json()
        except ValueError:
            body = {}
        decision = str((body or {}).get("decision") or "")
        if decision not in ("approve", "reject"):
            return _error(ErrorCode.VALIDATION_ERROR, "decision phai la 'approve' hoac 'reject'", 400)
        # confirm_id bat buoc: phai khop the xac nhan dang hien - tranh
        # approve nham lenh khac.
        confirm_id = str((body or {}).get("confirm_id") or "")
        if not confirm_id:
            return _error(ErrorCode.VALIDATION_ERROR, "thieu confirm_id", 400)
        slug = str((body or {}).get("thread") or "default")[:64]
        try:
            result = await run_in_threadpool(
                service.confirm, session, decision, thread_slug=slug, confirm_id=confirm_id
            )
            return _json({"ok": True, "data": _result_payload(result)})
        except GovernedError as exc:
            return _governed_error(exc)

    # ---------- helpers ----------

    def key_store_lookup(plaintext: str) -> Any:
        return service.key_store.lookup(hash_api_key(plaintext))


def _parse_receipt(raw: Any, max_bytes: int) -> ReceiptInput | None:
    if not raw or not isinstance(raw, dict):
        return None
    b64 = str(raw.get("content_base64") or "")
    if not b64:
        return None
    try:
        content = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise GovernedError(ErrorCode.VALIDATION_ERROR, "receipt.content_base64 khong hop le") from exc
    if not content or len(content) > max_bytes:
        raise GovernedError(
            ErrorCode.VALIDATION_ERROR,
            f"receipt qua lon hoac rong (max {max_bytes} bytes)",
        )
    return ReceiptInput(content=content, filename=safe_filename(str(raw.get("filename") or "")))


def _result_payload(result: Any) -> dict[str, Any]:
    return {
        "kind": result.kind,
        "text": result.text,
        "thread_id": result.thread_id,
        "pending": result.pending,
        "citations": result.citations,
        "abstained": result.abstained,
        "warnings": result.warnings,
    }
