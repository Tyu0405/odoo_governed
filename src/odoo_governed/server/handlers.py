"""Tool handlers cho GovernedKernel.

Phase 1: goi Odoo 19 that qua OdooAdapter + Json2Transport.
TUYET DOI khong post/confirm/unlink/payment/email/execute_kw.
"""

from __future__ import annotations

import base64
import contextlib
import time
from typing import Any

from odoo_governed.adapters.odoo.client import OdooAdapter
from odoo_governed.adapters.odoo.pf_client import PfClient, PfCredentialResolver, PfSession
from odoo_governed.auth.context import CallerContext
from odoo_governed.config import Settings
from odoo_governed.egress.filter import EgressFilter
from odoo_governed.errors import ErrorCode, GovernedError
from odoo_governed.extract.extractor import Extractor
from odoo_governed.extract.injection import InjectionScanner
from odoo_governed.extract.mathcheck import check_bill_math
from odoo_governed.policy.engine import PolicyEngine
from odoo_governed.policy.killswitch import KillSwitch
from odoo_governed.rag.citations import ABSTAIN_MESSAGE
from odoo_governed.rag.odoo_live import extract_odoo_intents, fetch_odoo_live, odoo_citation
from odoo_governed.rag.service import RagService
from odoo_governed.server.jobs import IngestionJob, IngestionJobStore, JobConflictError, new_job_id
from odoo_governed.server.kernel import Handler, HandlerResult

ALLOWED_MIME = {"application/pdf", "image/png", "image/jpeg", "text/plain", "message/rfc822"}

# Khi khong co PolicyEngine (test construct thu cong): chi cho 2 nhom doc
# du lieu it nhay cam nhat, fail-closed voi orders/bills.
_LIVE_FALLBACK_TOOLS = frozenset({"search_products", "search_partners"})

# Request song song cung idempotency_key: cho request dang chay toi da
# _IDEM_WAIT_S roi replay ket qua (TC-SEC-06); qua han -> loi ro rang.
_IDEM_WAIT_S = 30.0
_IDEM_POLL_S = 0.15


def _redact_rows(rows: list[dict[str, Any]], fields: list[str]) -> list[dict[str, Any]]:
    """An truong nhay cam theo policy (vd standard_price voi sales)."""
    if not fields:
        return rows
    return [{k: v for k, v in row.items() if k not in fields} for row in rows]


class Handlers:
    """Tap hop handler; moi method la mot Handler cho kernel."""

    def __init__(
        self,
        *,
        settings: Settings,
        adapter: OdooAdapter,
        extractor: Extractor,
        job_store: IngestionJobStore,
        killswitch: KillSwitch,
        egress: EgressFilter,
        scanner: InjectionScanner | None = None,
        audit_stats: Any = None,
        rag: RagService | None = None,
        policy: PolicyEngine | None = None,
        pf_resolver: PfCredentialResolver | None = None,
        pf_idem_store: Any = None,
    ) -> None:
        self._s = settings
        self._odoo = adapter
        self._extractor = extractor
        self._jobs = job_store
        self._ks = killswitch
        self._egress = egress
        self._scanner = scanner or InjectionScanner()
        self._audit_stats = audit_stats
        self._rag = rag
        self._policy = policy
        self._pf_resolver = pf_resolver
        if pf_idem_store is None:
            from odoo_governed.server.idempotency import InMemoryPfWriteIdempotencyStore

            pf_idem_store = InMemoryPfWriteIdempotencyStore()
        self._pf_idem = pf_idem_store

    def set_extractor(self, extractor: Extractor) -> None:
        """Doi extractor luc runtime (Admin Console cap nhat egress config)."""
        self._extractor = extractor

    # ================= Tier 0 =================

    def search_partners(self, _ctx: CallerContext, args: dict[str, Any]) -> HandlerResult:
        rows = self._odoo.search_partners(
            args["query"],
            partner_type=args.get("partner_type", "any"),
            vat=args.get("vat"),
            limit=args["limit"],
        )
        cites = [odoo_citation("res.partner", int(r["id"]), str(r.get("name", ""))) for r in rows]
        return HandlerResult(data={"partners": rows}, citations=cites)

    def search_products(self, _ctx: CallerContext, args: dict[str, Any]) -> HandlerResult:
        rows = self._odoo.search_products(
            args["query"],
            sku=args.get("sku"),
            include_stock=bool(args.get("include_stock", False)),
            limit=args["limit"],
        )
        rows = _redact_rows(rows, args.get("_redacted_fields", []))
        cites = [odoo_citation("product.product", int(r["id"]), str(r.get("name", ""))) for r in rows]
        return HandlerResult(data={"products": rows}, citations=cites)

    def get_sale_orders(self, _ctx: CallerContext, args: dict[str, Any]) -> HandlerResult:
        domain: list[Any] = []
        if args.get("partner_id"):
            domain.append(["partner_id", "=", args["partner_id"]])
        if args.get("order_ref"):
            domain.append(["name", "=", args["order_ref"]])
        if args.get("state"):
            domain.append(["state", "=", args["state"]])
        rows = self._odoo.get_sale_orders(domain, limit=args["limit"])
        cites = [odoo_citation("sale.order", int(r["id"]), str(r.get("name", ""))) for r in rows]
        return HandlerResult(data={"orders": rows}, citations=cites)

    def get_vendor_bills(self, _ctx: CallerContext, args: dict[str, Any]) -> HandlerResult:
        domain: list[Any] = []
        if args.get("partner_id"):
            domain.append(["partner_id", "=", args["partner_id"]])
        if args.get("invoice_ref"):
            domain.append(["ref", "=", args["invoice_ref"]])
        if args.get("state"):
            domain.append(["state", "=", args["state"]])
        rows = self._odoo.get_vendor_bills(domain, limit=args["limit"])
        cites = [odoo_citation("account.move", int(r["id"]), str(r.get("name", ""))) for r in rows]
        return HandlerResult(data={"bills": rows}, citations=cites)

    def get_crm_leads(self, _ctx: CallerContext, args: dict[str, Any]) -> HandlerResult:
        domain: list[Any] = []
        if args.get("partner_id"):
            domain.append(["partner_id", "=", args["partner_id"]])
        if args.get("email"):
            domain.append(["email_from", "ilike", args["email"]])
        if args.get("tag"):
            tag_id = self._odoo.get_crm_tag_id(args["tag"])
            if tag_id is None:
                return HandlerResult(data={"leads": []})
            domain.append(["tag_ids", "in", [tag_id]])
        rows = self._odoo.get_crm_leads(domain, limit=args["limit"])
        cites = [odoo_citation("crm.lead", int(r["id"]), str(r.get("name", ""))) for r in rows]
        return HandlerResult(data={"leads": rows}, citations=cites)

    def _tool_gate(self, ctx: CallerContext, tool: str) -> tuple[bool, tuple[str, ...]]:
        """Quyet dinh policy cua caller tren tool Tier 0 goc (FR-RAG-04).

        Tra (allowed, redacted_fields): lookup Odoo live trong RAG tuan theo
        dung quyen + field redaction ma caller co tren tool tuong ung.
        Khong co PolicyEngine (test construct thu cong) -> fallback
        _LIVE_FALLBACK_TOOLS: chi search_products/search_partners.
        """
        if self._policy is None:
            return tool in _LIVE_FALLBACK_TOOLS, ()
        d = self._policy.check(ctx.role, tool, ctx.env)
        return d.allowed, d.redacted_fields

    def hybrid_rag_query(self, ctx: CallerContext, args: dict[str, Any]) -> HandlerResult:
        if self._rag is None:
            raise GovernedError(
                ErrorCode.INSUFFICIENT_EVIDENCE,
                "Khong du du lieu trong pham vi quyen truy cap de tra loi chinh xac "
                "(RAG store chua cau hinh)",
                detail={"abstained": True},
            )
        # FR-RAG-04: khi cau hoi chua dinh danh Odoo (SKU/khach hang/SO/HD),
        # lay so lieu live qua adapter (read-only, cung RBAC + redact cua caller).
        odoo_records: list[dict[str, Any]] = []
        warnings: list[str] = []
        if args.get("include_odoo_live", True):
            intents = extract_odoo_intents(args["question"])
            if not intents.is_empty():
                try:
                    live = fetch_odoo_live(
                        self._odoo,
                        intents,
                        check_tool=lambda t: self._tool_gate(ctx, t),
                        extra_redacted=args.get("_redacted_fields", []),
                    )
                    odoo_records = live.records
                    warnings = live.warnings
                except GovernedError:
                    # Odoo loi -> degrade ve docs-only, van tra loi duoc (fail-visible).
                    warnings = ["ODOO_LIVE_UNAVAILABLE"]
        answer = self._rag.answer(
            caller_env=ctx.env,
            caller_roles=[ctx.role],
            question=args["question"],
            top_k=args["top_k"],
            doc_types=args.get("doc_types"),
            odoo_records=odoo_records,
        )
        if answer.abstained:
            raise GovernedError(
                ErrorCode.INSUFFICIENT_EVIDENCE,
                ABSTAIN_MESSAGE,
                detail={"abstained": True},
            )
        doc_cites = [c for c in answer.citations if c.startswith("[DOC:")]
        odoo_cites = [c for c in answer.citations if c.startswith("[ODOO:")]
        return HandlerResult(
            data={
                "answer_markdown": answer.answer_markdown,
                "confidence": answer.confidence,
                "abstained": False,
                "chunks_used": len(doc_cites),
                "odoo_records_used": len(odoo_cites),
                "odoo_records": [
                    {k: r[k] for k in ("model", "id", "display", "summary", "fields")} for r in odoo_records
                ],
            },
            warnings=warnings,
            citations=answer.citations,
        )

    def get_ingestion_job_status(self, _ctx: CallerContext, args: dict[str, Any]) -> HandlerResult:
        job: IngestionJob | None = None
        if args.get("job_id"):
            job = self._jobs.get_by_id(args["job_id"])
        elif args.get("idempotency_key"):
            job = self._jobs.get_by_idempotency_key(self._s.app_env, args["idempotency_key"])
        if job is None:
            raise GovernedError(ErrorCode.VALIDATION_ERROR, "Khong tim thay ingestion job")
        return HandlerResult(
            data={
                "job_id": job.job_id,
                "status": job.status,
                "warnings": job.warnings,
                "odoo_model": job.odoo_model,
                "odoo_record_id": job.odoo_record_id,
                "hitl_status": job.hitl_status,
                "trace_id": job.trace_id,
            }
        )

    def get_system_governance_status(self, _ctx: CallerContext, _args: dict[str, Any]) -> HandlerResult:
        flags = self._ks._flags(self._s.app_env) or []
        stats = self._audit_stats() if callable(self._audit_stats) else {}
        return HandlerResult(
            data={
                "env": self._s.app_env,
                "expected_odoo_db": self._s.expected_odoo_db,
                "data_egress_policy": self._s.data_egress_policy,
                "active_flags": [f.flag_key for f in flags],
                "egress_provider": self._egress.check_provider(getattr(self._extractor, "provider_name", "")),
                "audit_stats_24h": stats,
            }
        )

    # ================= Tier 1 =================

    def _idempotent_lookup(self, key: str) -> IngestionJob | None:
        job = self._jobs.get_by_idempotency_key(self._s.app_env, key)
        if job is not None and job.status == "COMPLETED":
            return job
        return None

    def _replay(self, job: IngestionJob) -> HandlerResult:
        return HandlerResult(
            data={
                "idempotent_replay": True,
                "job_id": job.job_id,
                "odoo_model": job.odoo_model,
                "odoo_record_id": job.odoo_record_id,
            },
            warnings=list(job.warnings),
            odoo_model=job.odoo_model,
            odoo_record_id=job.odoo_record_id,
        )

    def _begin_job(self, job: IngestionJob) -> tuple[IngestionJob, IngestionJob | None]:
        """Dat placeholder PROCESSING (chot UNIQUE env+idempotency_key).

        Tra (job_de_tiep_tuc, job_replay|None): neu trung key, cho request
        dang chay toi da _IDEM_WAIT_S roi tra job COMPLETED de caller replay -
        khong bao gio tao draft thu 2 (TC-SEC-06, NFR-02).
        """
        try:
            self._jobs.insert(job)
            return job, None
        except JobConflictError:
            pass
        deadline = time.monotonic() + _IDEM_WAIT_S
        while time.monotonic() < deadline:
            existing = self._jobs.get_by_idempotency_key(job.env, job.idempotency_key)
            if existing is None:
                time.sleep(_IDEM_POLL_S)
                continue
            if existing.status in ("PROCESSING", "FAILED"):
                # FAILED -> retry tren job cu; PROCESSING qua
                # job_stale_processing_s (request cu chet giua chung) ->
                # takeover. Ca 2 reclaim NGUYEN TU (conditional update) de
                # 2 request song song khong cung tao draft (TC-SEC-06).
                if self._jobs.try_takeover(existing.job_id, self._s.job_stale_processing_s):
                    existing.status = "PROCESSING"
                    existing.trace_id = ""
                    return existing, None
                time.sleep(_IDEM_POLL_S)
                continue
            if existing.status == "COMPLETED":
                return job, existing
            if existing.status == "DUPLICATE_DETECTED":
                raise GovernedError(
                    ErrorCode.DUPLICATE_DETECTED,
                    "Phat hien hoa don trung lap",
                    detail={
                        "job_id": existing.job_id,
                        "existing_move_id": existing.odoo_record_id,
                    },
                )
            if existing.status == "NEEDS_TRIAGE":
                raise GovernedError(
                    ErrorCode.NEEDS_TRIAGE,
                    "Khong khop duoc nha cung cap - khong tu tao res.partner (MVP)",
                    detail={"job_id": existing.job_id, "warnings": existing.warnings},
                )
            return job, existing
        raise GovernedError(
            ErrorCode.VALIDATION_ERROR,
            "Request cung idempotency_key dang duoc xu ly - thu lai sau",
        )

    def _fail_job(self, job: IngestionJob) -> None:
        """Danh FAILED placeholder khi handler loi giua chung (cho phep retry)."""
        if job.status != "PROCESSING":
            return
        job.status = "FAILED"
        with contextlib.suppress(Exception):
            if self._jobs.get_by_id(job.job_id) is not None:
                self._jobs.update(job)

    def _scan_content(self, text: str) -> list[str]:
        hits = self._scanner.scan(text)
        return ["INJECTION_SUSPECTED"] if hits else []

    def extract_and_create_draft_vendor_bill(
        self, _ctx: CallerContext, args: dict[str, Any]
    ) -> HandlerResult:
        key = args["idempotency_key"]
        env = self._s.app_env

        # FR-DOC-02: idempotency - replay neu job COMPLETED
        existing = self._idempotent_lookup(key)
        if existing is not None:
            return self._replay(existing)

        file_bytes = base64.b64decode(args["file_base64"])
        if len(file_bytes) > self._s.max_document_bytes:
            raise GovernedError(ErrorCode.POLICY_VIOLATION, "File vuot 15MB gioi han")

        job = IngestionJob(
            job_id=new_job_id(),
            env=env,
            idempotency_key=key,
            doc_kind="vendor_bill",
            source_channel=args["source_channel"],
            source_filename=args["filename"],
            status="PROCESSING",
        )
        persisted = False

        def _persist() -> HandlerResult | None:
            """Insert placeholder lan dau can ghi job; replay neu request song
            song cung idempotency_key da hoan tat (TC-SEC-06)."""
            nonlocal job, persisted
            if persisted:
                return None
            job, replay = self._begin_job(job)
            persisted = True
            return self._replay(replay) if replay is not None else None

        try:
            # Injection scan tren noi dung tho (TC-SEC-05)
            warnings = self._scan_content(file_bytes.decode("utf-8", errors="replace"))

            # Boc tach theo schema strict (FR-DOC-03)
            bill = self._extractor.extract_vendor_bill(file_bytes, filename=args["filename"])

            # FR-DOC-04: math check
            warnings += check_bill_math(bill, high_value_threshold=self._s.high_value_threshold)

            # FR-DOC-05a: doi chieu vendor tren Odoo that (vat -> email -> name;
            # chi chap nhan ung vien duy nhat; khong tu tao res.partner)
            match = self._odoo.find_vendor_partner(
                vat=bill.vendor_vat, email=bill.vendor_email, name=bill.vendor_name
            )
            partner = match["partner"]
            if partner is None:
                job.status = "NEEDS_TRIAGE"
                job.warnings = [*warnings, "VENDOR_UNMATCHED"]
                if replay_resp := _persist():
                    return replay_resp
                self._jobs.update(job)
                raise GovernedError(
                    ErrorCode.NEEDS_TRIAGE,
                    "Khong khop duoc nha cung cap - khong tu tao res.partner (MVP)",
                    detail={
                        "job_id": job.job_id,
                        "warnings": job.warnings,
                        "candidates": len(match["candidates"]),
                    },
                )
            if match["matched_by"] != "vat":
                warnings = [*warnings, f"VENDOR_MATCHED_BY_{str(match['matched_by']).upper()}"]

            # FR-DOC-05b: duplicate check
            dups = self._odoo.find_duplicate_bill(
                int(partner["id"]), bill.invoice_ref, bill.invoice_date, bill.grand_total
            )
            if dups:
                job.status = "DUPLICATE_DETECTED"
                job.warnings = [*warnings, "POSSIBLE_DUPLICATE"]
                if replay_resp := _persist():
                    return replay_resp
                self._jobs.update(job)
                raise GovernedError(
                    ErrorCode.DUPLICATE_DETECTED,
                    "Phat hien hoa don trung lap",
                    detail={"job_id": job.job_id, "existing_move_id": dups[0]["id"]},
                )

            if args.get("dry_run"):
                # dry_run khong tao gi: job chua persist -> tra ngay.
                return HandlerResult(
                    data={
                        "dry_run": True,
                        "partner_id": partner["id"],
                        "extraction": bill.model_dump(),
                        "job_id": job.job_id,
                    },
                    warnings=warnings,
                )

            if replay_resp := _persist():
                return replay_resp

            # FR-DOC-06: tao draft + attach + note tren Odoo that.
            move_id = self._odoo.create_draft_vendor_bill(
                {
                    "partner_id": partner["id"],
                    "ref": bill.invoice_ref,
                    "invoice_date": bill.invoice_date,
                    "invoice_date_due": bill.due_date or bill.invoice_date,
                    "currency_id": bill.currency,
                    "invoice_line_ids": [
                        [
                            0,
                            0,
                            {
                                "name": ln.description,
                                "quantity": ln.quantity,
                                "price_unit": ln.unit_price,
                            },
                        ]
                        for ln in bill.lines
                    ],
                }
            )
            self._odoo.create_attachment(
                {
                    "name": args["filename"],
                    "res_model": "account.move",
                    "res_id": move_id,
                    "datas": args["file_base64"],
                }
            )
            self._odoo.post_internal_note(
                "account.move",
                move_id,
                f"AI draft | warnings={warnings} | idem={key}",
            )

            job.status = "COMPLETED"
            job.odoo_model = "account.move"
            job.odoo_record_id = move_id
            job.warnings = warnings
            job.extracted_payload = bill.model_dump()
            self._jobs.update(job)

            return HandlerResult(
                data={"draft_move_id": move_id, "job_id": job.job_id, "partner_id": partner["id"]},
                warnings=warnings,
                odoo_model="account.move",
                odoo_record_id=move_id,
            )
        except Exception:
            self._fail_job(job)
            raise

    def create_draft_vendor_bill(self, _ctx: CallerContext, args: dict[str, Any]) -> HandlerResult:
        key = args["idempotency_key"]
        existing = self._idempotent_lookup(key)
        if existing is not None:
            return self._replay(existing)

        dups = self._odoo.find_duplicate_bill(
            args["partner_id"], args["invoice_ref"], args["invoice_date"], 0.0
        )
        if dups:
            raise GovernedError(
                ErrorCode.DUPLICATE_DETECTED,
                "Phat hien hoa don trung lap",
                detail={"existing_move_id": dups[0]["id"]},
            )

        if args.get("dry_run"):
            return HandlerResult(
                data={"dry_run": True, "partner_id": args["partner_id"], "lines": len(args["lines"])}
            )

        job = IngestionJob(
            job_id=new_job_id(),
            env=self._s.app_env,
            idempotency_key=key,
            doc_kind="vendor_bill",
            source_channel="manual",
            status="PROCESSING",
            warnings=list(args.get("warnings", [])),
        )
        job, replay = self._begin_job(job)
        if replay is not None:
            return self._replay(replay)
        try:
            move_id = self._odoo.create_draft_vendor_bill(
                {
                    "partner_id": args["partner_id"],
                    "ref": args["invoice_ref"],
                    "invoice_date": args["invoice_date"],
                    "invoice_date_due": args.get("due_date") or args["invoice_date"],
                    "invoice_line_ids": [
                        [
                            0,
                            0,
                            {
                                "name": ln["description"],
                                "quantity": ln["quantity"],
                                "price_unit": ln["unit_price"],
                            },
                        ]
                        for ln in args["lines"]
                    ],
                }
            )
            if args.get("attachment_base64"):
                self._odoo.create_attachment(
                    {
                        "name": f"bill_{args['invoice_ref']}",
                        "res_model": "account.move",
                        "res_id": move_id,
                        "datas": args["attachment_base64"],
                    }
                )
            self._odoo.post_internal_note(
                "account.move", move_id, f"AI draft | idem={key} | warnings={args.get('warnings', [])}"
            )
        except Exception:
            self._fail_job(job)
            raise

        job.status = "COMPLETED"
        job.odoo_model = "account.move"
        job.odoo_record_id = move_id
        self._jobs.update(job)
        return HandlerResult(
            data={"draft_move_id": move_id, "job_id": job.job_id},
            warnings=list(args.get("warnings", [])),
            odoo_model="account.move",
            odoo_record_id=move_id,
        )

    def extract_and_create_draft_rfq(self, _ctx: CallerContext, args: dict[str, Any]) -> HandlerResult:
        key = args["idempotency_key"]
        existing = self._idempotent_lookup(key)
        if existing is not None:
            return self._replay(existing)

        content = args["content_text_or_file"]
        warnings = self._scan_content(content)

        job = IngestionJob(
            job_id=new_job_id(),
            env=self._s.app_env,
            idempotency_key=key,
            doc_kind="crm_rfq",
            source_channel=args["source_channel"],
            status="PROCESSING",
        )
        persisted = False

        def _persist() -> HandlerResult | None:
            nonlocal job, persisted
            if persisted:
                return None
            job, replay = self._begin_job(job)
            persisted = True
            return self._replay(replay) if replay is not None else None

        try:
            rfq = self._extractor.extract_rfq(content)

            # FR-DOC-07: doi chieu partner (email -> phone -> ten) tren Odoo that.
            partner_match = self._odoo.find_contact_partner(
                email=rfq.email, phone=rfq.phone, name=rfq.company_name
            )
            partner = partner_match["partner"]

            # FR-DOC-07: khop product theo SKU truoc, roi ten; khong bia SKU/gia.
            matched_items: list[dict[str, Any]] = []
            unmatched_items: list[str] = []
            for item in rfq.requested_items:
                pm = self._odoo.match_product(item.sku_or_name)
                if pm["product"]:
                    matched_items.append({"product": pm["product"], "quantity": item.quantity})
                else:
                    unmatched_items.append(item.sku_or_name)
            if unmatched_items:
                warnings = [*warnings, "PRODUCT_UNMATCHED"]
            if rfq.requested_items and partner is None:
                warnings = [*warnings, "PARTNER_UNMATCHED"]

            if args.get("dry_run"):
                # dry_run khong tao gi: job chua persist -> tra ngay.
                return HandlerResult(
                    data={
                        "dry_run": True,
                        "extraction": rfq.model_dump(),
                        "job_id": job.job_id,
                        "partner": partner,
                        "matched_products": len(matched_items),
                        "unmatched_items": unmatched_items,
                    },
                    warnings=warnings,
                )

            if replay_resp := _persist():
                return replay_resp

            lead_id = self._odoo.create_draft_crm_lead(
                {
                    "name": rfq.summary or rfq.company_name or "AI RFQ",
                    "partner_id": partner["id"] if partner else None,
                    "contact_name": rfq.contact_name,
                    "email_from": rfq.email,
                    "phone": rfq.phone,
                    "description": rfq.summary,
                }
            )

            # FR-DOC-08: chi tao sale.order draft khi khop partner VA >=1 san pham.
            order_id: int | None = None
            if args.get("create_quotation_if_matched") and partner and matched_items:
                order_id = self._odoo.create_draft_quotation(
                    {
                        "partner_id": partner["id"],
                        "opportunity_id": lead_id,
                        "order_line": [
                            [
                                0,
                                0,
                                {
                                    "product_id": m["product"]["id"],
                                    "product_uom_qty": m["quantity"],
                                    "price_unit": m["product"]["list_price"],
                                },
                            ]
                            for m in matched_items
                        ],
                    }
                )

            note = f"AI draft | warnings={warnings} | idem={key}" + (
                f" | unmatched={unmatched_items}" if unmatched_items else ""
            )
            self._odoo.post_internal_note("crm.lead", lead_id, note)
            if order_id:
                self._odoo.post_internal_note(
                    "sale.order", order_id, f"AI draft | idem={key} | lead=#{lead_id}"
                )

            job.status = "COMPLETED"
            job.odoo_model = "crm.lead"
            job.odoo_record_id = lead_id
            job.warnings = warnings
            job.extracted_payload = rfq.model_dump()
            self._jobs.update(job)

            data: dict[str, Any] = {"draft_lead_id": lead_id, "job_id": job.job_id}
            if order_id:
                data["draft_order_id"] = order_id
            return HandlerResult(
                data=data,
                warnings=warnings,
                odoo_model="crm.lead",
                odoo_record_id=lead_id,
            )
        except Exception:
            self._fail_job(job)
            raise

    def create_draft_crm_lead(self, _ctx: CallerContext, args: dict[str, Any]) -> HandlerResult:
        key = args["idempotency_key"]
        existing = self._idempotent_lookup(key)
        if existing is not None:
            return self._replay(existing)

        if args.get("dry_run"):
            return HandlerResult(data={"dry_run": True, "name": args["name"]})

        job = IngestionJob(
            job_id=new_job_id(),
            env=self._s.app_env,
            idempotency_key=key,
            doc_kind="crm_rfq",
            source_channel="manual",
            status="PROCESSING",
        )
        job, replay = self._begin_job(job)
        if replay is not None:
            return self._replay(replay)
        try:
            lead_id = self._odoo.create_draft_crm_lead(
                {
                    "name": args["name"],
                    "partner_id": args.get("partner_id"),
                    "contact_name": args.get("contact_name"),
                    "email_from": args.get("email"),
                    "phone": args.get("phone"),
                    "description": args.get("description", ""),
                    # adapter tu gan tag `ai-draft` (FR-DOC-08)
                }
            )
            self._odoo.post_internal_note("crm.lead", lead_id, f"AI draft | idem={key}")
        except Exception:
            self._fail_job(job)
            raise

        job.status = "COMPLETED"
        job.odoo_model = "crm.lead"
        job.odoo_record_id = lead_id
        self._jobs.update(job)
        return HandlerResult(
            data={"draft_lead_id": lead_id, "job_id": job.job_id},
            odoo_model="crm.lead",
            odoo_record_id=lead_id,
        )

    def create_draft_quotation(self, _ctx: CallerContext, args: dict[str, Any]) -> HandlerResult:
        key = args["idempotency_key"]
        existing = self._idempotent_lookup(key)
        if existing is not None:
            return self._replay(existing)

        # Xac minh san pham ton tai (read-only) truoc khi tao draft
        existing_ids = self._odoo.verify_product_ids([ln["product_id"] for ln in args["lines"]])
        verified = [ln for ln in args["lines"] if int(ln["product_id"]) in existing_ids]
        unmatched = len(args["lines"]) - len(verified)
        warnings = ["PRODUCT_UNMATCHED"] if unmatched else []

        if args.get("dry_run"):
            return HandlerResult(
                data={"dry_run": True, "verified_lines": len(verified), "unmatched": unmatched},
                warnings=warnings,
            )

        job = IngestionJob(
            job_id=new_job_id(),
            env=self._s.app_env,
            idempotency_key=key,
            doc_kind="crm_rfq",
            source_channel="manual",
            status="PROCESSING",
            warnings=warnings,
        )
        job, replay = self._begin_job(job)
        if replay is not None:
            return self._replay(replay)
        try:
            order_id = self._odoo.create_draft_quotation(
                {
                    "partner_id": args["partner_id"],
                    "opportunity_id": args.get("lead_id"),
                    "order_line": [
                        [
                            0,
                            0,
                            {
                                "product_id": ln["product_id"],
                                "product_uom_qty": ln["quantity"],
                                **(
                                    {"price_unit": ln["price_unit"]}
                                    if ln.get("price_unit") is not None
                                    else {}
                                ),
                            },
                        ]
                        for ln in verified
                    ],
                }
            )
            if args.get("note"):
                self._odoo.post_internal_note("sale.order", order_id, args["note"])
            self._odoo.post_internal_note("sale.order", order_id, f"AI draft | idem={key}")
        except Exception:
            self._fail_job(job)
            raise

        job.status = "COMPLETED"
        job.odoo_model = "sale.order"
        job.odoo_record_id = order_id
        self._jobs.update(job)
        return HandlerResult(
            data={"draft_order_id": order_id, "job_id": job.job_id},
            warnings=warnings,
            odoo_model="sale.order",
            odoo_record_id=order_id,
        )

    def post_internal_note_on_draft(self, _ctx: CallerContext, args: dict[str, Any]) -> HandlerResult:
        # account.move/sale.order: chi khi state='draft'; crm.lead khong co state,
        # chi khi con tag `ai-draft` (SRS 4.3, muc post_internal_note_on_draft).
        if args["model"] == "crm.lead":
            if not self._odoo.record_has_ai_tag(args["record_id"]):
                raise GovernedError(
                    ErrorCode.POLICY_VIOLATION,
                    "Chi duoc ghi note len crm.lead con tag 'ai-draft'",
                )
        else:
            state = self._odoo.read_state(args["model"], args["record_id"])
            if state != "draft":
                raise GovernedError(
                    ErrorCode.POLICY_VIOLATION,
                    f"Chi duoc ghi note len ban ghi draft (state hien tai: '{state}')",
                )
        note_id = self._odoo.post_internal_note(args["model"], args["record_id"], args["body_text"])
        return HandlerResult(
            data={"note_id": note_id},
            odoo_model=args["model"],
            odoo_record_id=args["record_id"],
        )

    # ================= Personal Finance (profile odoo_nh, per-user key) =================

    def _pf_session(self, ctx: CallerContext) -> PfSession:
        """Giai ma credential cua scoped key dang goi + verify uid that.

        Fail-closed: profile odoo_nh chua cau hinh / credential thieu/het han /
        uid lech -> GovernedError (kernel ghi audit deny nhu moi handler khac).
        """
        if self._pf_resolver is None:
            raise GovernedError(
                ErrorCode.ODOO_UNAVAILABLE,
                "Profile odoo_nh chua cau hinh (ODOO_NH_BASE_URL trong) - tool pf_* bi khoa",
            )
        return self._pf_resolver.resolve(ctx)

    @staticmethod
    def _pf_client(session: PfSession) -> PfClient:
        return PfClient(session.transport, uid=session.odoo_uid)

    def pf_get_state(self, ctx: CallerContext, args: dict[str, Any]) -> HandlerResult:
        session = self._pf_session(ctx)
        state = self._pf_client(session).get_state(args["month"])
        cites = [
            odoo_citation("pf.transaction", int(t["id"]), str(t.get("note") or t.get("tx_type") or ""))
            for t in state["transactions"]
        ]
        cites += [
            odoo_citation("pf.wallet", int(w["id"]), str(w.get("name") or ""))
            for w in state["wallets"]
            if w.get("id")
        ]
        budget = state.get("budget") or {}
        if budget.get("id"):
            cites.append(
                odoo_citation("pf.budget", int(budget["id"]), f"monthly_limit={budget.get('monthly_limit')}")
            )
        return HandlerResult(data=state, citations=cites)

    def pf_add_transaction(self, ctx: CallerContext, args: dict[str, Any]) -> HandlerResult:
        session = self._pf_session(ctx)
        client = self._pf_client(session)

        tx_type = args["tx_type"]
        wallet_id = int(args["wallet_id"])
        dest_wallet_id = int(args["dest_wallet_id"]) if args.get("dest_wallet_id") else None
        category_id = int(args["category_id"]) if args.get("category_id") else None

        # Pydantic da strict; day la kiem chung SO HUUU: wallet/category phai
        # thuoc state cua chinh user nay (doi id sang record user khac -> chan).
        wallets = {int(w["id"]) for w in client.list_wallets()}
        categories = {int(c["id"]): c for c in client.list_categories()}
        if wallet_id not in wallets:
            raise GovernedError(ErrorCode.VALIDATION_ERROR, f"wallet_id {wallet_id} khong thuoc user nay")
        if tx_type == "transfer":
            if dest_wallet_id is None:
                raise GovernedError(ErrorCode.VALIDATION_ERROR, "tx_type=transfer bat buoc dest_wallet_id")
            if dest_wallet_id == wallet_id:
                raise GovernedError(ErrorCode.VALIDATION_ERROR, "vi nguon va vi nhan phai khac nhau")
            if dest_wallet_id not in wallets:
                raise GovernedError(
                    ErrorCode.VALIDATION_ERROR,
                    f"dest_wallet_id {dest_wallet_id} khong thuoc user nay",
                )
            category_id = None
        else:
            if category_id is None:
                raise GovernedError(ErrorCode.VALIDATION_ERROR, f"tx_type={tx_type} bat buoc category_id")
            cat = categories.get(category_id)
            if cat is None:
                raise GovernedError(
                    ErrorCode.VALIDATION_ERROR, f"category_id {category_id} khong thuoc user nay"
                )
            if cat.get("tx_type") != tx_type:
                raise GovernedError(
                    ErrorCode.VALIDATION_ERROR,
                    f"category {category_id} thuoc loai '{cat.get('tx_type')}', khong phai '{tx_type}'",
                )
            dest_wallet_id = None

        payload: dict[str, Any] = {
            "tx_type": tx_type,
            "amount": float(args["amount"]),
            "wallet_id": wallet_id,
            "dest_wallet_id": dest_wallet_id,
            "category_id": category_id,
            "tx_date": args.get("tx_date"),
            "note": (args.get("note") or "").strip(),
        }

        if args.get("dry_run"):
            return HandlerResult(data={"dry_run": True, "payload": payload})

        ikey = args.get("idempotency_key")
        scope = ctx.key_id or f"uid:{session.odoo_uid}"
        if ikey:
            # Claim-first chong race: chi ben gianh duoc key moi ghi that;
            # ben thua nhan replay (da ghi) hoac pending (dang ghi boi request
            # khac) - ca hai deu KHONG ghi lan hai.
            claim = self._pf_idem.claim(ctx.env, scope, "pf_add_transaction", str(ikey))
            if claim.status == "replay":
                return HandlerResult(data={**(claim.result or {}), "idempotent_replay": True})
            if claim.status == "pending":
                return HandlerResult(data={"idempotent_pending": True, "idempotency_key": str(ikey)})
        result = client.quick_add_transaction(payload)
        data = {"state": result}
        if ikey:
            self._pf_idem.complete(ctx.env, scope, "pf_add_transaction", str(ikey), data)
        return HandlerResult(data=data, odoo_model="pf.transaction")

    def pf_set_budget(self, ctx: CallerContext, args: dict[str, Any]) -> HandlerResult:
        session = self._pf_session(ctx)
        limit = float(args["limit_amount"])
        if args.get("dry_run"):
            return HandlerResult(data={"dry_run": True, "limit_amount": limit})
        ikey = args.get("idempotency_key")
        scope = ctx.key_id or f"uid:{session.odoo_uid}"
        if ikey:
            claim = self._pf_idem.claim(ctx.env, scope, "pf_set_budget", str(ikey))
            if claim.status == "replay":
                return HandlerResult(data={**(claim.result or {}), "idempotent_replay": True})
            if claim.status == "pending":
                return HandlerResult(data={"idempotent_pending": True, "idempotency_key": str(ikey)})
        result = self._pf_client(session).quick_set_monthly_budget(limit)
        data = {"state": result, "limit_amount": limit}
        if ikey:
            self._pf_idem.complete(ctx.env, scope, "pf_set_budget", str(ikey), data)
        return HandlerResult(data=data, odoo_model="pf.transaction")

    def as_dict(self) -> dict[str, Handler]:
        """Map ten tool -> handler tuong ung."""
        return {
            "search_partners": self.search_partners,
            "search_products": self.search_products,
            "get_sale_orders": self.get_sale_orders,
            "get_vendor_bills": self.get_vendor_bills,
            "get_crm_leads": self.get_crm_leads,
            "hybrid_rag_query": self.hybrid_rag_query,
            "get_ingestion_job_status": self.get_ingestion_job_status,
            "get_system_governance_status": self.get_system_governance_status,
            "extract_and_create_draft_vendor_bill": self.extract_and_create_draft_vendor_bill,
            "create_draft_vendor_bill": self.create_draft_vendor_bill,
            "extract_and_create_draft_rfq": self.extract_and_create_draft_rfq,
            "create_draft_crm_lead": self.create_draft_crm_lead,
            "create_draft_quotation": self.create_draft_quotation,
            "post_internal_note_on_draft": self.post_internal_note_on_draft,
            "pf_get_state": self.pf_get_state,
            "pf_add_transaction": self.pf_add_transaction,
            "pf_set_budget": self.pf_set_budget,
        }
