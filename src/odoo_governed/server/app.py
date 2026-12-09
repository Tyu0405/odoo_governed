"""FastMCP app: 2 transport (stdio, streamable-http) + /healthz (FR-MCP-01).

Moi MCP tool chi la vo boc goi GovernedKernel.invoke - pipeline
auth -> kill switch -> policy -> tool -> audit chay trong kernel.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

from mcp.server.fastmcp import Context, FastMCP
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse

from odoo_governed.config import Settings
from odoo_governed.server.kernel import GovernedKernel

if TYPE_CHECKING:
    from odoo_governed.server.bootstrap import Runtime


def _http_bearer(ctx: Context | None) -> str:
    """Lay Bearer token tu request HTTP (streamable-http); rong voi stdio."""
    if ctx is None:
        return ""
    try:
        req = getattr(ctx.request_context, "request", None)
        if req is None:
            return ""
        auth = getattr(req, "headers", {}).get("authorization", "")
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
    except Exception:
        return ""
    return ""


def _caller_key(ctx: Context | None, settings: Settings) -> str:
    """Uu tien Authorization header; stdio dung MCP_STDIO_API_KEY."""
    return _http_bearer(ctx) or settings.mcp_stdio_api_key


def _probe_db(settings: Settings) -> bool:
    """SELECT 1 tren service DB; True khi khong cau hinh DB (in-memory)."""
    if not settings.database_url:
        return True
    try:
        import psycopg

        with psycopg.connect(settings.database_url, connect_timeout=2) as conn:
            conn.execute("SELECT 1")
        return True
    except Exception:
        return False


def _probe_odoo(settings: Settings) -> bool:
    """GET /web/health tren Odoo; True khi chua cau hinh ODOO_BASE_URL."""
    if not settings.odoo_base_url:
        return True
    try:
        import httpx

        r = httpx.get(f"{settings.odoo_base_url}/web/health", timeout=2.0)
        return r.status_code == 200 and '"pass"' in r.text
    except Exception:
        return False


def build_server(
    settings: Settings,
    kernel: GovernedKernel,
    *,
    admin: Any = None,
    chat: Any = None,
) -> FastMCP:
    """Dung FastMCP server dang ky day du tool contracts (+ Admin Console + Chat)."""
    mcp: FastMCP = FastMCP(
        "odoo-governed",
        instructions=(
            "Governed Odoo MCP: chi tra cuu read-only va tao draft. "
            "Khong bao gio post/confirm/unlink/gui email."
        ),
    )

    def _call(ctx: Context | None, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        return kernel.invoke(api_key=_caller_key(ctx, settings), tool_name=tool, args=args)

    # ---- Tier 0 read-only ----

    @mcp.tool(name="search_partners")
    def search_partners(
        ctx: Context,
        query: str,
        partner_type: str = "any",
        vat: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        """Tim res.partner toi gian (id, name, vat, email, phone) + citations."""
        return _call(
            ctx,
            "search_partners",
            {
                "query": query,
                "partner_type": partner_type,
                "vat": vat,
                "limit": limit,
            },
        )

    @mcp.tool(name="search_products")
    def search_products(
        ctx: Context,
        query: str,
        sku: str | None = None,
        include_stock: bool = False,
        limit: int = 10,
    ) -> dict[str, Any]:
        """Tim product.product; an standard_price voi role sales."""
        return _call(
            ctx,
            "search_products",
            {
                "query": query,
                "sku": sku,
                "include_stock": include_stock,
                "limit": limit,
            },
        )

    @mcp.tool(name="get_sale_orders")
    def get_sale_orders(
        ctx: Context,
        partner_id: int | None = None,
        order_ref: str | None = None,
        state: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        """Tra cuu bao gia/don ban + trang thai + tong tien + citations."""
        return _call(
            ctx,
            "get_sale_orders",
            {
                "partner_id": partner_id,
                "order_ref": order_ref,
                "state": state,
                "limit": limit,
            },
        )

    @mcp.tool(name="get_vendor_bills")
    def get_vendor_bills(
        ctx: Context,
        partner_id: int | None = None,
        invoice_ref: str | None = None,
        state: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        """Tra cuu hoa don mua hang (chan role sales)."""
        return _call(
            ctx,
            "get_vendor_bills",
            {
                "partner_id": partner_id,
                "invoice_ref": invoice_ref,
                "state": state,
                "limit": limit,
            },
        )

    @mcp.tool(name="get_crm_leads")
    def get_crm_leads(
        ctx: Context,
        partner_id: int | None = None,
        email: str | None = None,
        tag: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        """Tra cuu CRM lead hien huu (chong tao trung lead)."""
        return _call(
            ctx,
            "get_crm_leads",
            {
                "partner_id": partner_id,
                "email": email,
                "tag": tag,
                "limit": limit,
            },
        )

    @mcp.tool(name="hybrid_rag_query")
    def hybrid_rag_query(
        ctx: Context,
        question: str,
        include_odoo_live: bool = True,
        doc_types: list[str] | None = None,
        top_k: int = 5,
    ) -> dict[str, Any]:
        """Hybrid RAG: trich dan bat buoc, RBAC pre-filter, abstain khi thieu nguon."""
        return _call(
            ctx,
            "hybrid_rag_query",
            {
                "question": question,
                "include_odoo_live": include_odoo_live,
                "doc_types": doc_types,
                "top_k": top_k,
            },
        )

    @mcp.tool(name="get_ingestion_job_status")
    def get_ingestion_job_status(
        ctx: Context,
        job_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Trang thai job boc tach, warning flags, odoo_record_id, HITL."""
        return _call(
            ctx,
            "get_ingestion_job_status",
            {
                "job_id": job_id,
                "idempotency_key": idempotency_key,
            },
        )

    @mcp.tool(name="get_system_governance_status")
    def get_system_governance_status(ctx: Context) -> dict[str, Any]:
        """env + trang thai kill switch + thong ke ALLOW/DENY 24h."""
        return _call(ctx, "get_system_governance_status", {})

    # ---- Tier 1 draft-only write ----

    @mcp.tool(name="extract_and_create_draft_vendor_bill")
    def extract_and_create_draft_vendor_bill(
        ctx: Context,
        idempotency_key: str,
        file_base64: str,
        filename: str,
        source_channel: str = "api_upload",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Boc tach -> math check -> doi chieu -> draft account.move (khong bao gio post)."""
        return _call(
            ctx,
            "extract_and_create_draft_vendor_bill",
            {
                "idempotency_key": idempotency_key,
                "file_base64": file_base64,
                "filename": filename,
                "source_channel": source_channel,
                "dry_run": dry_run,
            },
        )

    @mcp.tool(name="create_draft_vendor_bill")
    def create_draft_vendor_bill(
        ctx: Context,
        idempotency_key: str,
        partner_id: int,
        invoice_ref: str,
        invoice_date: str,
        currency: str,
        lines: list[dict[str, Any]],
        due_date: str | None = None,
        attachment_base64: str | None = None,
        warnings: list[str] | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Tao account.move draft tu payload da kiem chung."""
        return _call(
            ctx,
            "create_draft_vendor_bill",
            {
                "idempotency_key": idempotency_key,
                "partner_id": partner_id,
                "invoice_ref": invoice_ref,
                "invoice_date": invoice_date,
                "due_date": due_date,
                "currency": currency,
                "lines": lines,
                "attachment_base64": attachment_base64,
                "warnings": warnings or [],
                "dry_run": dry_run,
            },
        )

    @mcp.tool(name="extract_and_create_draft_rfq")
    def extract_and_create_draft_rfq(
        ctx: Context,
        idempotency_key: str,
        content_text_or_file: str,
        source_channel: str = "email",
        create_quotation_if_matched: bool = True,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Boc tach RFQ -> crm.lead (+ sale.order draft neu khop). Khong confirm/email."""
        return _call(
            ctx,
            "extract_and_create_draft_rfq",
            {
                "idempotency_key": idempotency_key,
                "content_text_or_file": content_text_or_file,
                "source_channel": source_channel,
                "create_quotation_if_matched": create_quotation_if_matched,
                "dry_run": dry_run,
            },
        )

    @mcp.tool(name="create_draft_crm_lead")
    def create_draft_crm_lead(
        ctx: Context,
        idempotency_key: str,
        name: str,
        partner_id: int | None = None,
        contact_name: str | None = None,
        email: str | None = None,
        phone: str | None = None,
        description: str = "",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Tao crm.lead gan tag ai-draft + internal note."""
        return _call(
            ctx,
            "create_draft_crm_lead",
            {
                "idempotency_key": idempotency_key,
                "name": name,
                "partner_id": partner_id,
                "contact_name": contact_name,
                "email": email,
                "phone": phone,
                "description": description,
                "dry_run": dry_run,
            },
        )

    @mcp.tool(name="create_draft_quotation")
    def create_draft_quotation(
        ctx: Context,
        idempotency_key: str,
        partner_id: int,
        lines: list[dict[str, Any]],
        lead_id: int | None = None,
        note: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Tao sale.order draft voi san pham da xac minh ton tai."""
        return _call(
            ctx,
            "create_draft_quotation",
            {
                "idempotency_key": idempotency_key,
                "partner_id": partner_id,
                "lines": lines,
                "lead_id": lead_id,
                "note": note,
                "dry_run": dry_run,
            },
        )

    @mcp.tool(name="post_internal_note_on_draft")
    def post_internal_note_on_draft(
        ctx: Context,
        model: str,
        record_id: int,
        body_text: str,
    ) -> dict[str, Any]:
        """Ghi mail.mt_note len ban ghi draft (partner_ids=[], khong gui email)."""
        return _call(
            ctx,
            "post_internal_note_on_draft",
            {
                "model": model,
                "record_id": record_id,
                "body_text": body_text,
            },
        )

    # ---- Personal Finance (profile odoo_nh, credential per-user) ----

    @mcp.tool(name="pf_get_state")
    def pf_get_state(ctx: Context, month: str) -> dict[str, Any]:
        """So thu chi ca nhan theo thang YYYY-MM. So du `balance` do Odoo tinh.

        Chi search_read tren pf.* - khong goi get_quick_state (method do tu
        ghi du lieu mac dinh). Credential: API key Odoo cua chinh scoped key.
        """
        return _call(ctx, "pf_get_state", {"month": month})

    @mcp.tool(name="pf_add_transaction")
    def pf_add_transaction(
        ctx: Context,
        tx_type: str,
        amount: float,
        wallet_id: int,
        dest_wallet_id: int | None = None,
        category_id: int | None = None,
        tx_date: str | None = None,
        note: str | None = None,
        dry_run: bool = False,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Them giao dich (income/expense/transfer) cua chinh user, co dry_run."""
        return _call(
            ctx,
            "pf_add_transaction",
            {
                "tx_type": tx_type,
                "amount": amount,
                "wallet_id": wallet_id,
                "dest_wallet_id": dest_wallet_id,
                "category_id": category_id,
                "tx_date": tx_date,
                "note": note,
                "dry_run": dry_run,
                "idempotency_key": idempotency_key,
            },
        )

    @mcp.tool(name="pf_set_budget")
    def pf_set_budget(
        ctx: Context,
        limit_amount: float,
        dry_run: bool = False,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Dat han muc chi thang cua chinh user, co dry_run."""
        return _call(
            ctx,
            "pf_set_budget",
            {
                "limit_amount": limit_amount,
                "dry_run": dry_run,
                "idempotency_key": idempotency_key,
            },
        )

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(_request: Request) -> JSONResponse:
        # env_handshake phan anh handshake LUC STARTUP (verify_environment) -
        # luon True o day vi serve khong chay khi handshake fail; marker
        # governed.env doi SAU khi serve khong bi endpoint nay bat lai.
        # /healthz xanh = handshake startup OK + DB song + Odoo song.
        # Probes sync (psycopg/httpx) chay tren threadpool - khong block
        # event loop de /mcp + admin routes van tra loi trong luc probe.
        checks = {
            "env_handshake": True,
            "db": await run_in_threadpool(_probe_db, settings),
            "odoo": await run_in_threadpool(_probe_odoo, settings),
        }
        ok = all(checks.values())
        return JSONResponse(
            {"status": "ok" if ok else "degraded", "env": settings.app_env, "checks": checks},
            status_code=200 if ok else 503,
        )

    if admin is not None:
        from odoo_governed.admin.http import register_admin_routes

        register_admin_routes(mcp, admin, settings)

    if chat is not None:
        from odoo_governed.chat.http import register_chat_routes

        register_chat_routes(mcp, service=chat.service, sessions=chat.sessions, settings=settings)

    return mcp


def serve(settings: Settings, runtime: Runtime | GovernedKernel) -> None:
    """Chay server theo MCP_TRANSPORT (stdio | streamable-http).

    `runtime` la ket qua build_runtime() (kernel + stores). Truyen thang
    GovernedKernel (tu hop le thu) van duoc - Admin Console se khong co.
    """
    from odoo_governed.server.bootstrap import (
        Runtime,
        build_admin_service,
        build_agent_service,
    )

    if isinstance(runtime, Runtime):
        kernel = runtime.kernel
        admin = build_admin_service(runtime)
        # Trang chat can ADMIN_MASTER_KEY de ma hoa scoped key trong session +
        # chi co nghia tren HTTP; thieu key -> khong mount /chat (fail-closed).
        chat = (
            build_agent_service(runtime)
            if (settings.admin_master_key.get_secret_value() and settings.mcp_transport == "streamable-http")
            else None
        )
    else:
        kernel = runtime
        admin = None
        chat = None
    mcp = build_server(settings, kernel, admin=admin, chat=chat)
    if settings.mcp_transport == "streamable-http":
        import uvicorn

        from odoo_governed.server.http_security import apply_http_hardening

        # streamable-http boc middleware cung: security headers + rate limit
        # per IP tren endpoint MCP (hardening prod, khong ap cho stdio).
        app = apply_http_hardening(
            mcp.streamable_http_app(),
            rpm=settings.http_rate_limit_rpm,
            mcp_path=mcp.settings.streamable_http_path,
        )
        config = uvicorn.Config(
            app,
            host=settings.mcp_host,
            port=settings.mcp_port,
            log_level=mcp.settings.log_level.lower(),
        )
        import anyio

        anyio.run(uvicorn.Server(config).serve)
    else:
        mcp.run(transport="stdio")


def _stdio_key_from_env() -> str:
    return os.environ.get("MCP_STDIO_API_KEY", "")
