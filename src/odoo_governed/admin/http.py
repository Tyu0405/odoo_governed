"""Dang ky route `/admin/api/*` len FastMCP app (server-to-server, HOANGDN-235).

Admin Console khong con giao dien web trong service nay - UI la app Odoo
`governed_admin` goi API qua backend addon; CLI `odoo-gov` la phuong an du
phong khi Odoo sap.

Bao mat bat buoc:
- `Authorization: Bearer <ADMIN_API_KEY>` tren moi request, so sanh bang
  hmac.compare_digest. ADMIN_API_KEY rong -> 503 fail-closed.
- `X-Governed-Actor: <login>` bat buoc + validate; ghi vao audit_logs
  (caller_id = `admin-console:<login>`).
- API key tuyet doi cam qua URL query; rate limit per-IP cho lan xac thuc sai.
- CORS: khong cap origin ngoai (Origin khac host -> 403, khong cap header).
- Security header tren moi response /admin/*.
"""

from __future__ import annotations

import hmac
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlparse

from mcp.server.fastmcp import FastMCP
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from odoo_governed.admin.auth import (
    ACTOR_HEADER,
    FORBIDDEN_QUERY_PARAMS,
    AuthRateLimiter,
    bearer_token,
    parse_actor,
)
from odoo_governed.admin.service import ADMIN_ACTOR, AdminService
from odoo_governed.admin.stores import AuditListFilters
from odoo_governed.audit.export import parse_iso_utc
from odoo_governed.config import Settings
from odoo_governed.errors import ErrorCode, GovernedError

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

_ERROR_STATUS = {
    ErrorCode.VALIDATION_ERROR: 400,
    ErrorCode.AUTH_DENIED: 401,
    ErrorCode.RBAC_FORBIDDEN: 403,
    ErrorCode.POLICY_VIOLATION: 403,
    ErrorCode.INTERNAL_ERROR: 500,
}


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
    """Gan toan bo route /admin/api/* vao FastMCP app (custom_route)."""
    limiter = AuthRateLimiter()

    def _reject_query_key(request: Request) -> JSONResponse | None:
        if FORBIDDEN_QUERY_PARAMS & set(request.query_params):
            return _error(
                ErrorCode.VALIDATION_ERROR,
                "API key qua URL query bi cam - dung Authorization: Bearer",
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

    async def _guard(request: Request) -> tuple[str, JSONResponse | None]:
        """Bearer + actor + origin cho moi request /admin/api/*.

        Tra (caller_id audit, loi); caller_id rong khi co loi.
        caller_id = `admin-console:<login Odoo>` khi hop le.
        """
        if err := _reject_query_key(request):
            return "", err
        if err := _check_origin(request):
            return "", err
        configured = settings.admin_api_key.get_secret_value()
        if not configured:
            return "", _error(
                ErrorCode.INTERNAL_ERROR,
                "ADMIN_API_KEY chua cau hinh - /admin/api/* bi khoa (fail-closed)",
                503,
            )
        presented = bearer_token(request)
        if not presented or not hmac.compare_digest(presented.encode("utf-8"), configured.encode("utf-8")):
            ip = request.client.host if request.client else "unknown"
            if not limiter.allow(ip):
                return "", _error(
                    ErrorCode.RATE_LIMITED,
                    "Qua nhieu lan xac thuc sai - thu lai sau",
                    429,
                )
            await run_in_threadpool(
                service.record_auth_failure,
                actor=parse_actor(request),
                detail="bearer thieu/sai",
            )
            return "", _error(ErrorCode.AUTH_DENIED, "Bearer token khong dung", 401)
        actor = parse_actor(request)
        if actor is None:
            return "", _error(
                ErrorCode.VALIDATION_ERROR,
                f"Thieu/sai header {ACTOR_HEADER} (login Odoo, toi da 64 ky tu)",
                400,
            )
        return f"{ADMIN_ACTOR}:{actor}", None

    # ---------- API ----------

    @mcp.custom_route("/admin/api/overview", methods=["GET"], include_in_schema=False)
    async def api_overview(request: Request) -> Response:
        _a, err = await _guard(request)
        if err:
            return err
        return _json({"ok": True, "data": await run_in_threadpool(service.overview)})

    @mcp.custom_route("/admin/api/killswitch", methods=["POST"], include_in_schema=False)
    async def api_killswitch(request: Request) -> Response:
        actor, err = await _guard(request)
        if err:
            return err
        try:
            body = await request.json()
            result = await run_in_threadpool(
                service.set_killswitch,
                flag_key=str(body.get("flag_key", "")),
                is_enabled=bool(body.get("is_enabled")),
                reason=str(body.get("reason", "")),
                actor=actor,
            )
            return _json({"ok": True, "data": result})
        except GovernedError as exc:
            return _governed_error(exc)

    @mcp.custom_route("/admin/api/sandbox/reset", methods=["POST"], include_in_schema=False)
    async def api_sandbox_reset(request: Request) -> Response:
        actor, err = await _guard(request)
        if err:
            return err
        try:
            return _json({"ok": True, "data": await run_in_threadpool(service.sandbox_reset, actor=actor)})
        except GovernedError as exc:
            return _governed_error(exc)

    @mcp.custom_route("/admin/api/audit-logs", methods=["GET"], include_in_schema=False)
    async def api_audit_logs(request: Request) -> Response:
        _a, err = await _guard(request)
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
        actor, err = await _guard(request)
        if err:
            return err
        try:
            body = await request.json()
            ts_from = parse_iso_utc(str(body.get("from", "")))
            ts_to = parse_iso_utc(str(body.get("to", "")))
            result = await run_in_threadpool(service.export_audit, ts_from=ts_from, ts_to=ts_to, actor=actor)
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
        _a, err = await _guard(request)
        if err:
            return err
        return _json({"ok": True, "data": await run_in_threadpool(service.list_keys)})

    @mcp.custom_route("/admin/api/keys", methods=["POST"], include_in_schema=False)
    async def api_keys_create(request: Request) -> Response:
        actor, err = await _guard(request)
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
                actor=actor,
            )
            return _json({"ok": True, "data": result}, status=201)
        except GovernedError as exc:
            return _governed_error(exc)

    @mcp.custom_route("/admin/api/keys/{key_id}/revoke", methods=["POST"], include_in_schema=False)
    async def api_keys_revoke(request: Request) -> Response:
        actor, err = await _guard(request)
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
                actor=actor,
            )
            return _json({"ok": True, "data": result})
        except GovernedError as exc:
            return _governed_error(exc)

    # ---- user Odoo credentials (pf_* per-user; GET chi tra masked) ----

    @mcp.custom_route("/admin/api/credentials", methods=["GET"], include_in_schema=False)
    async def api_credentials_list(request: Request) -> Response:
        _a, err = await _guard(request)
        if err:
            return err
        try:
            return _json({"ok": True, "data": await run_in_threadpool(service.list_credentials)})
        except GovernedError as exc:
            return _governed_error(exc)

    @mcp.custom_route("/admin/api/credentials", methods=["PUT"], include_in_schema=False)
    async def api_credentials_attach(request: Request) -> Response:
        actor, err = await _guard(request)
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
                actor=actor,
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
        actor, err = await _guard(request)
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
                actor=actor,
            )
            return _json({"ok": True, "data": result})
        except GovernedError as exc:
            return _governed_error(exc)

    @mcp.custom_route("/admin/api/egress-config", methods=["GET"], include_in_schema=False)
    async def api_egress_get(request: Request) -> Response:
        _a, err = await _guard(request)
        if err:
            return err
        return _json({"ok": True, "data": await run_in_threadpool(service.get_egress_config)})

    @mcp.custom_route("/admin/api/egress-config", methods=["PUT"], include_in_schema=False)
    async def api_egress_put(request: Request) -> Response:
        actor, err = await _guard(request)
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
                actor=actor,
            )
            return _json({"ok": True, "data": result})
        except GovernedError as exc:
            return _governed_error(exc)

    @mcp.custom_route("/admin/api/egress-config/test-zdr", methods=["POST"], include_in_schema=False)
    async def api_test_zdr(request: Request) -> Response:
        actor, err = await _guard(request)
        if err:
            return err
        try:
            return _json({"ok": True, "data": await run_in_threadpool(service.test_zdr, actor=actor)})
        except GovernedError as exc:
            return _governed_error(exc)

    @mcp.custom_route("/admin/api/policy", methods=["GET"], include_in_schema=False)
    async def api_policy(request: Request) -> Response:
        _a, err = await _guard(request)
        if err:
            return err
        return _json({"ok": True, "data": await run_in_threadpool(service.policy_preview)})
