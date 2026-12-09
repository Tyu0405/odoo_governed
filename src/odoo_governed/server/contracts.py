"""Khai bao contract cho tat ca MCP tools.

TUYET DOI khong co tool nao goi post/confirm/unlink/payment/send email
hay execute_kw generic.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ToolTier = Literal["tier0_read", "tier1_draft", "admin_control"]
TIER0: ToolTier = "tier0_read"
TIER1: ToolTier = "tier1_draft"
ADMIN: ToolTier = "admin_control"


class _StrictIn(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------- Input schemas (Pydantic strict, FR-MCP-04) ----------


class SearchPartnersIn(_StrictIn):
    query: str = Field(min_length=1, max_length=200)
    partner_type: Literal["customer", "supplier", "any"] = "any"
    vat: str | None = Field(default=None, max_length=64)
    limit: int = Field(default=10, ge=1, le=20)


class SearchProductsIn(_StrictIn):
    query: str = Field(min_length=1, max_length=200)
    sku: str | None = Field(default=None, max_length=128)
    include_stock: bool = False
    limit: int = Field(default=10, ge=1, le=20)


class GetSaleOrdersIn(_StrictIn):
    partner_id: int | None = None
    order_ref: str | None = Field(default=None, max_length=128)
    state: str | None = Field(default=None, max_length=32)
    limit: int = Field(default=10, ge=1, le=20)


class GetVendorBillsIn(_StrictIn):
    partner_id: int | None = None
    invoice_ref: str | None = Field(default=None, max_length=128)
    state: str | None = Field(default=None, max_length=32)
    limit: int = Field(default=10, ge=1, le=20)


class GetCrmLeadsIn(_StrictIn):
    partner_id: int | None = None
    email: str | None = Field(default=None, max_length=320)
    tag: str | None = Field(default=None, max_length=128)
    limit: int = Field(default=10, ge=1, le=20)


class HybridRagQueryIn(_StrictIn):
    question: str = Field(min_length=3, max_length=4000)
    include_odoo_live: bool = True
    doc_types: list[str] | None = None
    top_k: int = Field(default=5, ge=1, le=8)


class GetIngestionJobStatusIn(_StrictIn):
    job_id: str | None = Field(default=None, max_length=64)
    idempotency_key: str | None = Field(default=None, max_length=128)


class BillLineIn(_StrictIn):
    description: str = Field(min_length=1, max_length=2000)
    quantity: float = Field(gt=0)
    unit_price: float = Field(ge=0)
    tax_rate: float = Field(default=0.0, ge=0, le=1.0)


class CreateDraftVendorBillIn(_StrictIn):
    idempotency_key: str = Field(min_length=8, max_length=128)
    partner_id: int = Field(gt=0)
    invoice_ref: str = Field(min_length=1, max_length=128)
    invoice_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    due_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    currency: str = Field(min_length=3, max_length=3)
    lines: list[BillLineIn] = Field(min_length=1, max_length=500)
    attachment_base64: str | None = Field(default=None)
    warnings: list[str] = Field(default_factory=list, max_length=50)
    dry_run: bool = False


class ExtractVendorBillIn(_StrictIn):
    idempotency_key: str = Field(min_length=8, max_length=128)
    file_base64: str = Field(min_length=1)
    filename: str = Field(min_length=1, max_length=260)
    source_channel: str = Field(default="api_upload", max_length=64)
    dry_run: bool = False


class ExtractRfqIn(_StrictIn):
    idempotency_key: str = Field(min_length=8, max_length=128)
    content_text_or_file: str = Field(min_length=1, max_length=200_000)
    source_channel: str = Field(default="email", max_length=64)
    create_quotation_if_matched: bool = True
    dry_run: bool = False


class CreateDraftCrmLeadIn(_StrictIn):
    idempotency_key: str = Field(min_length=8, max_length=128)
    name: str = Field(min_length=1, max_length=500)
    partner_id: int | None = None
    contact_name: str | None = Field(default=None, max_length=500)
    email: str | None = Field(default=None, max_length=320)
    phone: str | None = Field(default=None, max_length=64)
    description: str = Field(default="", max_length=5000)
    dry_run: bool = False


class QuotationLineIn(_StrictIn):
    product_id: int = Field(gt=0)
    quantity: float = Field(gt=0)
    price_unit: float | None = Field(default=None, ge=0)


class CreateDraftQuotationIn(_StrictIn):
    idempotency_key: str = Field(min_length=8, max_length=128)
    partner_id: int = Field(gt=0)
    lines: list[QuotationLineIn] = Field(min_length=1, max_length=200)
    lead_id: int | None = None
    note: str | None = Field(default=None, max_length=2000)
    dry_run: bool = False


class PostInternalNoteIn(_StrictIn):
    model: Literal["account.move", "crm.lead", "sale.order"]
    record_id: int = Field(gt=0)
    body_text: str = Field(min_length=1, max_length=5000)


# ---------- Personal Finance (addon hsoft_personal_finance, profile odoo_nh) ----------


class PfGetStateIn(_StrictIn):
    month: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")


class PfAddTransactionIn(_StrictIn):
    tx_type: Literal["income", "expense", "transfer"]
    amount: float = Field(gt=0)
    wallet_id: int = Field(gt=0)
    dest_wallet_id: int | None = Field(default=None, gt=0)
    category_id: int | None = Field(default=None, gt=0)
    tx_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    note: str | None = Field(default=None, max_length=500)
    dry_run: bool = False
    # Dedupe server-side: replay cung key tra ket qua cu (quick_add khong
    # idempotent). Agent HITL dat = confirm_id; client tu dat cung duoc.
    idempotency_key: str | None = Field(default=None, max_length=128)


class PfSetBudgetIn(_StrictIn):
    limit_amount: float = Field(ge=0)
    dry_run: bool = False
    idempotency_key: str | None = Field(default=None, max_length=128)


@dataclass(frozen=True)
class ToolContract:
    """Contract 1 tool: ten, tier, input model, mo ta, ma loi co the tra."""

    name: str
    tier: ToolTier
    input_model: type[BaseModel] | None
    description: str
    error_codes: tuple[str, ...] = field(default_factory=tuple)


_COMMON = ("AUTH_DENIED", "RBAC_FORBIDDEN", "KILL_SWITCH_ACTIVE", "POLICY_VIOLATION", "VALIDATION_ERROR")

TOOL_CONTRACTS: dict[str, ToolContract] = {
    c.name: c
    for c in [
        # ---- Tier 0 read-only ----
        ToolContract(
            "search_partners",
            TIER0,
            SearchPartnersIn,
            "Tim res.partner toi gian + citation.",
            _COMMON,
        ),
        ToolContract(
            "search_products",
            TIER0,
            SearchProductsIn,
            "Tim product.product (an standard_price voi role sales).",
            _COMMON,
        ),
        ToolContract(
            "get_sale_orders",
            TIER0,
            GetSaleOrdersIn,
            "Tra cuu bao gia/don ban + citations.",
            _COMMON,
        ),
        ToolContract(
            "get_vendor_bills",
            TIER0,
            GetVendorBillsIn,
            "Tra cuu hoa don mua hang (chan role sales).",
            _COMMON,
        ),
        ToolContract(
            "get_crm_leads",
            TIER0,
            GetCrmLeadsIn,
            "Tra cuu CRM lead hien huu.",
            _COMMON,
        ),
        ToolContract(
            "hybrid_rag_query",
            TIER0,
            HybridRagQueryIn,
            "Hybrid RAG: trich dan bat buoc + RBAC pre-filter + abstain.",
            (*_COMMON, "INSUFFICIENT_EVIDENCE"),
        ),
        ToolContract(
            "get_ingestion_job_status",
            TIER0,
            GetIngestionJobStatusIn,
            "Trang thai job boc tach + HITL.",
            _COMMON,
        ),
        ToolContract(
            "get_system_governance_status",
            TIER0,
            None,
            "env + trang thai kill switch + thong ke ALLOW/DENY 24h.",
            _COMMON,
        ),
        # ---- Tier 1 draft-only write ----
        ToolContract(
            "extract_and_create_draft_vendor_bill",
            TIER1,
            ExtractVendorBillIn,
            "Boc tach -> math check -> doi chieu -> draft account.move.",
            (*_COMMON, "DUPLICATE_DETECTED", "NEEDS_TRIAGE", "ODOO_UNAVAILABLE"),
        ),
        ToolContract(
            "create_draft_vendor_bill",
            TIER1,
            CreateDraftVendorBillIn,
            "Tao account.move draft tu payload da kiem chung.",
            (*_COMMON, "DUPLICATE_DETECTED", "ODOO_UNAVAILABLE"),
        ),
        ToolContract(
            "extract_and_create_draft_rfq",
            TIER1,
            ExtractRfqIn,
            "Boc tach RFQ -> crm.lead (+ sale.order draft neu khop).",
            (*_COMMON, "DUPLICATE_DETECTED", "NEEDS_TRIAGE", "ODOO_UNAVAILABLE"),
        ),
        ToolContract(
            "create_draft_crm_lead",
            TIER1,
            CreateDraftCrmLeadIn,
            "Tao crm.lead gan tag ai-draft + internal note.",
            (*_COMMON, "ODOO_UNAVAILABLE"),
        ),
        ToolContract(
            "create_draft_quotation",
            TIER1,
            CreateDraftQuotationIn,
            "Tao sale.order draft voi san pham da xac minh.",
            (*_COMMON, "ODOO_UNAVAILABLE"),
        ),
        ToolContract(
            "post_internal_note_on_draft",
            TIER1,
            PostInternalNoteIn,
            "Ghi mail.mt_note len ban draft (partner_ids=[], khong email).",
            (*_COMMON, "POLICY_VIOLATION", "ODOO_UNAVAILABLE"),
        ),
        # ---- Personal Finance (profile odoo_nh, credential per-user) ----
        ToolContract(
            "pf_get_state",
            TIER0,
            PfGetStateIn,
            "So thu chi ca nhan: search_read pf.wallet/category/budget/transaction theo thang.",
            (*_COMMON, "ODOO_UNAVAILABLE"),
        ),
        ToolContract(
            "pf_add_transaction",
            TIER1,
            PfAddTransactionIn,
            "Them giao dich qua pf.transaction.quick_add_transaction (co dry_run).",
            (*_COMMON, "ODOO_UNAVAILABLE"),
        ),
        ToolContract(
            "pf_set_budget",
            TIER1,
            PfSetBudgetIn,
            "Dat han muc chi thang qua quick_set_monthly_budget (co dry_run).",
            (*_COMMON, "ODOO_UNAVAILABLE"),
        ),
    ]
}

# Ten tool KHONG BAO GIO duoc ton tai tren MCP surface
FORBIDDEN_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "odoo_execute_kw",
        "execute_kw",
        "action_post",
        "post_vendor_bill",
        "confirm_sale_order",
        "action_confirm",
        "action_quotation_send",
        "action_register_payment",
        "send_email",
        "unlink_record",
        "delete_record",
        "raw_sql",
        # pf_*: tuyet doi khong tool xoa/sua giao dich hay sua vi
        "pf_delete_transaction",
        "pf_save_wallet",
        "pf_update_transaction",
    }
)

assert not (set(TOOL_CONTRACTS) & FORBIDDEN_TOOL_NAMES)
