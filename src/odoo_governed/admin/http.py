"""Dang ky route Admin Console len FastMCP app (`/admin/*`).

Bao mat bat buoc:
- Moi `/admin/*` (tru trang login + asset login) yeu cau phien cookie ky.
- API key chi nhan qua POST /admin/api/login (JSON body); tuyet doi cam qua
  URL query. So sanh bang hmac.compare_digest.
- Request doi trang thai (POST/PUT/DELETE) bat buoc CSRF header + cung origin.
- CORS: khong cho origin ngoai (Origin khac host -> 403, khong cap header).
- Security header tren moi response /admin/*.
- Rate limit login admin.
"""

from __future__ import annotations

import hmac
import json
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from mcp.server.fastmcp import FastMCP
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response

from odoo_governed.admin.service import AdminService
from odoo_governed.admin.sessions import (
    CSRF_HEADER,
    FORBIDDEN_QUERY_PARAMS,
    SESSION_COOKIE,
    issue_session,
    verify_session,
)
from odoo_governed.admin.stores import AuditListFilters
from odoo_governed.audit.export import parse_iso_utc
from odoo_governed.config import Settings
from odoo_governed.errors import ErrorCode, GovernedError

WEB_DIR = Path(__file__).resolve().parent / "web"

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

_LOGIN_RATE_MAX = 5
_LOGIN_RATE_WINDOW_S = 60.0
_MUTATING = {"POST", "PUT", "PATCH", "DELETE"}

# Asset khong can phien (trang login dung chung stylesheet).
_PUBLIC_ASSETS = {"login.js", "admin.css"}

_ERROR_STATUS = {
    ErrorCode.VALIDATION_ERROR: 400,
    ErrorCode.AUTH_DENIED: 401,
    ErrorCode.RBAC_FORBIDDEN: 403,
    ErrorCode.POLICY_VIOLATION: 403,
    ErrorCode.INTERNAL_ERROR: 500,
}


class _LoginRateLimiter:
    """Sliding-window limiter in-memory cho POST /admin/api/login (per IP)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._clock = clock
        self._last_sweep = clock()

    def allow(self, ip: str) -> bool:
        now = self._clock()
        self._sweep(now)
        window = self._hits.setdefault(ip, deque())
        while window and now - window[0] >= _LOGIN_RATE_WINDOW_S:
            window.popleft()
        if len(window) >= _LOGIN_RATE_MAX:
            return False
        window.append(now)
        return True

    def _sweep(self, now: float) -> None:
        """Don IP het hit trong window - tranh _hits phinh vo han."""
        if now - self._last_sweep < _LOGIN_RATE_WINDOW_S:
            return
        self._last_sweep = now
        for ip in [k for k, w in self._hits.items() if not w or now - w[-1] >= _LOGIN_RATE_WINDOW_S]:
            del self._hits[ip]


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


def register_admin_routes(mcp: FastMCP, service: AdminService, settings: Settings) -> None:
    """Gan toan bo route /admin/* vao FastMCP app (custom_route)."""
    limiter = _LoginRateLimiter()
    static_files = {p.name for p in WEB_DIR.iterdir() if p.is_file()} if WEB_DIR.is_dir() else set()

    def _session(request: Request) -> dict[str, Any] | None:
        return verify_session(request.cookies.get(SESSION_COOKIE, ""), settings.admin_api_key)

    def _reject_query_key(request: Request) -> JSONResponse | None:
        if FORBIDDEN_QUERY_PARAMS & set(request.query_params):
            return _error(
                ErrorCode.VALIDATION_ERROR,
                "API key qua URL query bi cam - dung POST /admin/api/login",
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

    def _guard(request: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
        """Kiem tra session + CSRF + origin cho API da dang nhap."""
        if err := _reject_query_key(request):
            return None, err
        session = _session(request)
        if session is None:
            return None, _error(ErrorCode.AUTH_DENIED, "Chua dang nhap Admin Console", 401)
        if request.method in _MUTATING:
            if err := _check_origin(request):
                return None, err
            csrf = request.headers.get(CSRF_HEADER, "")
            if not csrf or not hmac.compare_digest(csrf, session["csrf"]):
                return None, _error("CSRF_FAILED", "Thieu/sai CSRF token", 403)
        return session, None

    async def _html(name: str) -> Response:
        path = WEB_DIR / name
        data = await run_in_threadpool(path.read_bytes)
        return _secure(Response(data, media_type=_CONTENT_TYPES[".html"]))

    # ---------- Pages ----------

    @mcp.custom_route("/admin/login", methods=["GET"], include_in_schema=False)
    async def admin_login_page(request: Request) -> Response:
        if err := _reject_query_key(request):
            return err
        if _session(request) is not None:
            return _secure(RedirectResponse("/admin/"))
        return await _html("login.html")

    @mcp.custom_route("/admin", methods=["GET"], include_in_schema=False)
    @mcp.custom_route("/admin/", methods=["GET"], include_in_schema=False)
    async def admin_index(request: Request) -> Response:
        if err := _reject_query_key(request):
            return err
        if _session(request) is None:
            return _secure(RedirectResponse("/admin/login"))
        return await _html("index.html")

    @mcp.custom_route("/admin/static/{name}", methods=["GET"], include_in_schema=False)
    async def admin_static(request: Request) -> Response:
        if err := _reject_query_key(request):
            return err
        name = str(request.path_params["name"])
        if name not in static_files:
            return _error("NOT_FOUND", "asset khong ton tai", 404)
        # Asset trang login public; index.html + admin.js yeu cau phien.
        if name not in _PUBLIC_ASSETS and _session(request) is None:
            return _error(ErrorCode.AUTH_DENIED, "Chua dang nhap", 401)
        path = WEB_DIR / name
        data = await run_in_threadpool(path.read_bytes)
        return _secure(
            Response(
                data,
                media_type=_CONTENT_TYPES.get(path.suffix, "application/octet-stream"),
            )
        )

    # ---------- Auth ----------

    @mcp.custom_route("/admin/api/login", methods=["POST"], include_in_schema=False)
    async def admin_login(request: Request) -> Response:
        if err := _reject_query_key(request):
            return err
        ip = request.client.host if request.client else "unknown"
        if not limiter.allow(ip):
            return _error("RATE_LIMITED", "Qua nhieu lan dang nhap - thu lai sau", 429)
        if not settings.admin_api_key:
            return _error(
                ErrorCode.INTERNAL_ERROR,
                "ADMIN_API_KEY chua cau hinh - Admin Console bi khoa",
                503,
            )
        try:
            body = await request.json()
        except ValueError:
            body = {}
        presented = str((body or {}).get("api_key", ""))
        if not presented or not hmac.compare_digest(presented, settings.admin_api_key):
            await run_in_threadpool(service.record_login, ok=False, detail="api key sai/thieu")
            return _error(ErrorCode.AUTH_DENIED, "API key khong dung", 401)
        token, payload = issue_session(settings.admin_api_key, ttl_s=settings.admin_session_ttl_s)
        await run_in_threadpool(service.record_login, ok=True)
        resp = _json(
            {
                "ok": True,
                "csrf": payload["csrf"],
                "key_fp": payload["kfp"],
                "expires_at": payload["exp"],
            }
        )
        resp.set_cookie(
            SESSION_COOKIE,
            token,
            max_age=int(settings.admin_session_ttl_s),
            path="/admin",
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
        )
        return resp

    @mcp.custom_route("/admin/api/logout", methods=["POST"], include_in_schema=False)
    async def admin_logout(request: Request) -> Response:
        _s, err = _guard(request)
        if err:
            return err
        await run_in_threadpool(service.record_logout)
        resp = _json({"ok": True})
        resp.delete_cookie(SESSION_COOKIE, path="/admin")
        return resp

    @mcp.custom_route("/admin/api/session", methods=["GET"], include_in_schema=False)
    async def admin_session(request: Request) -> Response:
        session, err = _guard(request)
        if err or session is None:
            return err or _error(ErrorCode.AUTH_DENIED, "Chua dang nhap", 401)
        return _json(
            {
                "ok": True,
                "csrf": session["csrf"],
                "key_fp": session["kfp"],
                "exp": session["exp"],
            }
        )

    # ---------- API ----------

    @mcp.custom_route("/admin/api/overview", methods=["GET"], include_in_schema=False)
    async def api_overview(request: Request) -> Response:
        _s, err = _guard(request)
        if err:
            return err
        return _json({"ok": True, "data": await run_in_threadpool(service.overview)})

    @mcp.custom_route("/admin/api/killswitch", methods=["POST"], include_in_schema=False)
    async def api_killswitch(request: Request) -> Response:
        _s, err = _guard(request)
        if err:
            return err
        try:
            body = await request.json()
            result = await run_in_threadpool(
                service.set_killswitch,
                flag_key=str(body.get("flag_key", "")),
                is_enabled=bool(body.get("is_enabled")),
                reason=str(body.get("reason", "")),
            )
            return _json({"ok": True, "data": result})
        except GovernedError as exc:
            return _governed_error(exc)

    @mcp.custom_route("/admin/api/sandbox/reset", methods=["POST"], include_in_schema=False)
    async def api_sandbox_reset(request: Request) -> Response:
        _s, err = _guard(request)
        if err:
            return err
        try:
            return _json({"ok": True, "data": await run_in_threadpool(service.sandbox_reset)})
        except GovernedError as exc:
            return _governed_error(exc)

    @mcp.custom_route("/admin/api/audit-logs", methods=["GET"], include_in_schema=False)
    async def api_audit_logs(request: Request) -> Response:
        _s, err = _guard(request)
        if err:
            return err
        qp = request.query_params
        try:
            now = datetime.now(UTC)
            ts_from = parse_iso_utc(qp["from"]) if qp.get("from") else now - timedelta(hours=24)
            ts_to = parse_iso_utc(qp["to"]) if qp.get("to") else now
            filters = AuditListFilters(
                env=service.export_filename_env(),
                ts_from=ts_from,
                ts_to=ts_to,
                decision=qp.get("decision") or None,
                tool_name=qp.get("tool_name") or None,
                caller_role=qp.get("caller_role") or None,
                search=qp.get("q") or None,
                limit=min(int(qp.get("limit", "200")), 500),
                offset=max(int(qp.get("offset", "0")), 0),
            )
            return _json({"ok": True, "data": await run_in_threadpool(service.list_audit, filters)})
        except GovernedError as exc:
            return _governed_error(exc)
        except ValueError:
            return _error(ErrorCode.VALIDATION_ERROR, "tham so loc khong hop le", 400)

    @mcp.custom_route("/admin/api/audit-logs/export", methods=["POST"], include_in_schema=False)
    async def api_audit_export(request: Request) -> Response:
        _s, err = _guard(request)
        if err:
            return err
        try:
            body = await request.json()
            ts_from = parse_iso_utc(str(body.get("from", "")))
            ts_to = parse_iso_utc(str(body.get("to", "")))
            result = await run_in_threadpool(service.export_audit, ts_from=ts_from, ts_to=ts_to)
        except GovernedError as exc:
            return _governed_error(exc)
        resp = Response(
            result["data"],
            media_type="application/gzip",
            headers={
                "Content-Disposition": f'attachment; filename="{result["filename"]}"',
                "X-Export-Manifest": json.dumps(result["manifest"], default=str),
            },
        )
        return _secure(resp)

    @mcp.custom_route("/admin/api/keys", methods=["GET"], include_in_schema=False)
    async def api_keys_list(request: Request) -> Response:
        _s, err = _guard(request)
        if err:
            return err
        return _json({"ok": True, "data": await run_in_threadpool(service.list_keys)})

    @mcp.custom_route("/admin/api/keys", methods=["POST"], include_in_schema=False)
    async def api_keys_create(request: Request) -> Response:
        _s, err = _guard(request)
        if err:
            return err
        try:
            body = await request.json()
            expires_raw = body.get("expires_at")
            expires_at = parse_iso_utc(str(expires_raw)) if expires_raw else None
            result = await run_in_threadpool(
                service.create_key,
                caller_id=str(body.get("caller_id", "")),
                caller_role=str(body.get("caller_role", "")),
                expires_at=expires_at,
            )
            return _json({"ok": True, "data": result}, status=201)
        except GovernedError as exc:
            return _governed_error(exc)

    @mcp.custom_route("/admin/api/keys/{key_id}/revoke", methods=["POST"], include_in_schema=False)
    async def api_keys_revoke(request: Request) -> Response:
        _s, err = _guard(request)
        if err:
            return err
        try:
            body = await request.json()
        except ValueError:
            body = {}
        try:
            result = await run_in_threadpool(
                service.revoke_key,
                key_id=str(request.path_params["key_id"]),
                reason=str((body or {}).get("reason", "")),
            )
            return _json({"ok": True, "data": result})
        except GovernedError as exc:
            return _governed_error(exc)

    # ---- user Odoo credentials (pf_* per-user; GET chi tra masked) ----

    @mcp.custom_route("/admin/api/credentials", methods=["GET"], include_in_schema=False)
    async def api_credentials_list(request: Request) -> Response:
        _s, err = _guard(request)
        if err:
            return err
        try:
            return _json({"ok": True, "data": await run_in_threadpool(service.list_credentials)})
        except GovernedError as exc:
            return _governed_error(exc)

    @mcp.custom_route("/admin/api/credentials", methods=["PUT"], include_in_schema=False)
    async def api_credentials_attach(request: Request) -> Response:
        _s, err = _guard(request)
        if err:
            return err
        try:
            body = await request.json()
        except ValueError:
            body = {}
        try:
            expires_raw = (body or {}).get("expires_at")
            expires_at = parse_iso_utc(str(expires_raw)) if expires_raw else None
            result = await run_in_threadpool(
                service.attach_credential,
                scoped_key_id=str((body or {}).get("scoped_key_id", "")),
                odoo_login=str((body or {}).get("odoo_login", "")),
                odoo_uid=int((body or {}).get("odoo_uid") or 0),
                odoo_api_key=str((body or {}).get("odoo_api_key", "")),
                expires_at=expires_at,
            )
            return _json({"ok": True, "data": result})
        except GovernedError as exc:
            return _governed_error(exc)
        except (TypeError, ValueError):
            return _error(ErrorCode.VALIDATION_ERROR, "expires_at/odoo_uid khong hop le", 400)

    @mcp.custom_route(
        "/admin/api/credentials/{scoped_key_id}/revoke",
        methods=["POST"],
        include_in_schema=False,
    )
    async def api_credentials_revoke(request: Request) -> Response:
        _s, err = _guard(request)
        if err:
            return err
        try:
            body = await request.json()
        except ValueError:
            body = {}
        try:
            result = await run_in_threadpool(
                service.revoke_credential,
                scoped_key_id=str(request.path_params["scoped_key_id"]),
                reason=str((body or {}).get("reason", "")),
            )
            return _json({"ok": True, "data": result})
        except GovernedError as exc:
            return _governed_error(exc)

    @mcp.custom_route("/admin/api/egress-config", methods=["GET"], include_in_schema=False)
    async def api_egress_get(request: Request) -> Response:
        _s, err = _guard(request)
        if err:
            return err
        return _json({"ok": True, "data": await run_in_threadpool(service.get_egress_config)})

    @mcp.custom_route("/admin/api/egress-config", methods=["PUT"], include_in_schema=False)
    async def api_egress_put(request: Request) -> Response:
        _s, err = _guard(request)
        if err:
            return err
        try:
            body = await request.json()
            key_raw = body.get("openrouter_api_key")
            if key_raw is not None and not isinstance(key_raw, str):
                return _error(
                    ErrorCode.VALIDATION_ERROR,
                    "openrouter_api_key phai la chuoi",
                    400,
                )
            openrouter_key = key_raw or None
            result = await run_in_threadpool(
                service.put_egress_config,
                data_egress_policy=str(body.get("data_egress_policy", "")),
                extractor_model=str(body.get("extractor_model", "")),
                openrouter_api_key=openrouter_key,
            )
            return _json({"ok": True, "data": result})
        except GovernedError as exc:
            return _governed_error(exc)

    @mcp.custom_route("/admin/api/egress-config/test-zdr", methods=["POST"], include_in_schema=False)
    async def api_test_zdr(request: Request) -> Response:
        _s, err = _guard(request)
        if err:
            return err
        try:
            return _json({"ok": True, "data": await run_in_threadpool(service.test_zdr)})
        except GovernedError as exc:
            return _governed_error(exc)

    @mcp.custom_route("/admin/api/policy", methods=["GET"], include_in_schema=False)
    async def api_policy(request: Request) -> Response:
        _s, err = _guard(request)
        if err:
            return err
        return _json({"ok": True, "data": await run_in_threadpool(service.policy_preview)})
