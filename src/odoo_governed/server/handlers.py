"""Tool handlers cho GovernedKernel.

Phase 0: phan goi Odoo qua OdooAdapter (co the la FakeOdooTransport);
chu nao chua co thi TODO ro rang. TUYET DOI khong post/confirm/unlink/
payment/email/execute_kw.
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from typing import Any

from odoo_governed.adapters.odoo.client import OdooAdapter
from odoo_governed.auth.context import CallerContext
from odoo_governed.config import Settings
from odoo_governed.egress.filter import EgressFilter
from odoo_governed.errors import ErrorCode, GovernedError
from odoo_governed.extract.extractor import Extractor
from odoo_governed.extract.injection import InjectionScanner
from odoo_governed.extract.mathcheck import check_bill_math
from odoo_governed.policy.killswitch import KillSwitch
from odoo_governed.rag.citations import ABSTAIN_MESSAGE
from odoo_governed.rag.service import RagService
from odoo_governed.server.jobs import IngestionJob, IngestionJobStore, new_job_id
from odoo_governed.server.kernel import Handler, HandlerResult

ALLOWED_MIME = {"application/pdf", "image/png", "image/jpeg", "text/plain", "message/rfc822"}


def _odoo_citation(model: str, rec_id: int, display: str = "") -> str:
    return f"[ODOO: {model}#{rec_id} ({display}) @ {datetime.now(UTC).isoformat()}]"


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

    # ================= Tier 0 =================

    def search_partners(self, _ctx: CallerContext, args: dict[str, Any]) -> HandlerResult:
        rows = self._odoo.search_partners(args["query"], limit=args["limit"])
        cites = [_odoo_citation("res.partner", int(r["id"]), str(r.get("name", ""))) for r in rows]
        return HandlerResult(data={"partners": rows}, citations=cites)

    def search_products(self, _ctx: CallerContext, args: dict[str, Any]) -> HandlerResult:
        rows = self._odoo.search_products(args["query"], limit=args["limit"])
        rows = _redact_rows(rows, args.get("_redacted_fields", []))
        cites = [_odoo_citation("product.product", int(r["id"]), str(r.get("name", ""))) for r in rows]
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
        cites = [_odoo_citation("sale.order", int(r["id"]), str(r.get("name", ""))) for r in rows]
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
        cites = [_odoo_citation("account.move", int(r["id"]), str(r.get("name", ""))) for r in rows]
        return HandlerResult(data={"bills": rows}, citations=cites)

    def get_crm_leads(self, _ctx: CallerContext, args: dict[str, Any]) -> HandlerResult:
        domain: list[Any] = []
        if args.get("partner_id"):
            domain.append(["partner_id", "=", args["partner_id"]])
        if args.get("email"):
            domain.append(["email_from", "ilike", args["email"]])
        rows = self._odoo.get_crm_leads(domain, limit=args["limit"])
        cites = [_odoo_citation("crm.lead", int(r["id"]), str(r.get("name", ""))) for r in rows]
        return HandlerResult(data={"leads": rows}, citations=cites)

    def hybrid_rag_query(self, ctx: CallerContext, args: dict[str, Any]) -> HandlerResult:
        if self._rag is None:
            raise GovernedError(
                ErrorCode.INSUFFICIENT_EVIDENCE,
                "Khong du du lieu trong pham vi quyen truy cap de tra loi chinh xac "
                "(RAG store chua cau hinh)",
                detail={"abstained": True},
            )
        answer = self._rag.answer(
            caller_env=ctx.env,
            caller_roles=[ctx.role],
            question=args["question"],
            top_k=args["top_k"],
            doc_types=args.get("doc_types"),
        )
        if answer.abstained:
            raise GovernedError(
                ErrorCode.INSUFFICIENT_EVIDENCE,
                ABSTAIN_MESSAGE,
                detail={"abstained": True},
            )
        # FR-RAG-04 (join Odoo live) chua trien khai - Phase sau.
        warnings = ["ODOO_LIVE_CHUA_TICH_HOP"] if args.get("include_odoo_live") else []
        return HandlerResult(
            data={
                "answer_markdown": answer.answer_markdown,
                "confidence": answer.confidence,
                "abstained": False,
                "chunks_used": len(answer.citations),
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
                "egress_provider": self._egress.check_provider(""),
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
        self._jobs.insert(job)

        # Injection scan tren noi dung tho (TC-SEC-05)
        warnings = self._scan_content(file_bytes.decode("utf-8", errors="replace"))

        # Boc tach theo schema strict (FR-DOC-03)
        bill = self._extractor.extract_vendor_bill(file_bytes, filename=args["filename"])

        # FR-DOC-04: math check
        warnings += check_bill_math(bill, high_value_threshold=self._s.high_value_threshold)

        # FR-DOC-05a: doi chieu vendor (stub - can Odoo that; khong tu tao partner)
        partners = self._odoo.search_partners(bill.vendor_name or "", limit=5) if bill.vendor_name else []
        partner = partners[0] if len(partners) == 1 else None
        if partner is None:
            job.status = "NEEDS_TRIAGE"
            job.warnings = [*warnings, "VENDOR_UNMATCHED"]
            self._jobs.update(job)
            raise GovernedError(
                ErrorCode.NEEDS_TRIAGE,
                "Khong khop duoc nha cung cap - khong tu tao res.partner (MVP)",
                detail={"job_id": job.job_id, "warnings": job.warnings},
            )

        # FR-DOC-05b: duplicate check
        dups = self._odoo.find_duplicate_bill(
            int(partner["id"]), bill.invoice_ref, bill.invoice_date, bill.grand_total
        )
        if dups:
            job.status = "DUPLICATE_DETECTED"
            job.warnings = [*warnings, "POSSIBLE_DUPLICATE"]
            self._jobs.update(job)
            raise GovernedError(
                ErrorCode.DUPLICATE_DETECTED,
                "Phat hien hoa don trung lap",
                detail={"job_id": job.job_id, "existing_move_id": dups[0]["id"]},
            )

        if args.get("dry_run"):
            return HandlerResult(
                data={
                    "dry_run": True,
                    "partner_id": partner["id"],
                    "extraction": bill.model_dump(),
                    "job_id": job.job_id,
                },
                warnings=warnings,
            )

        # FR-DOC-06: tao draft + attach + note + verify state
        # TODO(Phase 1): noi Odoo that; hien chay duoc voi FakeOdooTransport.
        move_id = self._odoo.create_draft_vendor_bill(
            {
                "partner_id": partner["id"],
                "ref": bill.invoice_ref,
                "invoice_date": bill.invoice_date,
                "invoice_date_due": bill.due_date,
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

        move_id = self._odoo.create_draft_vendor_bill(
            {
                "partner_id": args["partner_id"],
                "ref": args["invoice_ref"],
                "invoice_date": args["invoice_date"],
                "invoice_date_due": args.get("due_date"),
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

        job = IngestionJob(
            job_id=new_job_id(),
            env=self._s.app_env,
            idempotency_key=key,
            doc_kind="vendor_bill",
            source_channel="manual",
            status="COMPLETED",
            odoo_model="account.move",
            odoo_record_id=move_id,
            warnings=list(args.get("warnings", [])),
        )
        self._jobs.insert(job)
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
        self._jobs.insert(job)

        rfq = self._extractor.extract_rfq(content)

        # TODO(Phase 1): doi chieu partner/product/stock tren Odoo that.
        # Phase 0: chi tao crm.lead draft, khong bia SKU/gia.
        if args.get("dry_run"):
            return HandlerResult(
                data={"dry_run": True, "extraction": rfq.model_dump(), "job_id": job.job_id},
                warnings=warnings,
            )

        lead_id = self._odoo.create_draft_crm_lead(
            {
                "name": rfq.summary or rfq.company_name or "AI RFQ",
                "contact_name": rfq.contact_name,
                "email_from": rfq.email,
                "phone": rfq.phone,
                "description": rfq.summary,
            }
        )
        self._odoo.post_internal_note("crm.lead", lead_id, f"AI draft | warnings={warnings} | idem={key}")

        job.status = "COMPLETED"
        job.odoo_model = "crm.lead"
        job.odoo_record_id = lead_id
        job.warnings = warnings
        job.extracted_payload = rfq.model_dump()
        self._jobs.update(job)

        return HandlerResult(
            data={"draft_lead_id": lead_id, "job_id": job.job_id},
            warnings=warnings,
            odoo_model="crm.lead",
            odoo_record_id=lead_id,
        )

    def create_draft_crm_lead(self, _ctx: CallerContext, args: dict[str, Any]) -> HandlerResult:
        key = args["idempotency_key"]
        existing = self._idempotent_lookup(key)
        if existing is not None:
            return self._replay(existing)

        if args.get("dry_run"):
            return HandlerResult(data={"dry_run": True, "name": args["name"]})

        lead_id = self._odoo.create_draft_crm_lead(
            {
                "name": args["name"],
                "partner_id": args.get("partner_id"),
                "contact_name": args.get("contact_name"),
                "email_from": args.get("email"),
                "phone": args.get("phone"),
                "description": args.get("description", ""),
                # TODO(Phase 1): gan tag ai-draft khi co crm.tag id tren Odoo
            }
        )
        self._odoo.post_internal_note("crm.lead", lead_id, f"AI draft | idem={key}")

        job = IngestionJob(
            job_id=new_job_id(),
            env=self._s.app_env,
            idempotency_key=key,
            doc_kind="crm_rfq",
            source_channel="manual",
            status="COMPLETED",
            odoo_model="crm.lead",
            odoo_record_id=lead_id,
        )
        self._jobs.insert(job)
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
        verified: list[dict[str, Any]] = []
        unmatched = 0
        for ln in args["lines"]:
            found = self._odoo.search_products(str(ln["product_id"]), limit=1)
            if found:
                verified.append(ln)
            else:
                unmatched += 1
        warnings = ["PRODUCT_UNMATCHED"] if unmatched else []

        if args.get("dry_run"):
            return HandlerResult(
                data={"dry_run": True, "verified_lines": len(verified), "unmatched": unmatched},
                warnings=warnings,
            )

        order_id = self._odoo.create_draft_quotation(
            {
                "partner_id": args["partner_id"],
                "order_line": [
                    [
                        0,
                        0,
                        {
                            "product_id": ln["product_id"],
                            "product_uom_qty": ln["quantity"],
                            **({"price_unit": ln["price_unit"]} if ln.get("price_unit") is not None else {}),
                        },
                    ]
                    for ln in verified
                ],
            }
        )
        if args.get("note"):
            self._odoo.post_internal_note("sale.order", order_id, args["note"])
        self._odoo.post_internal_note("sale.order", order_id, f"AI draft | idem={key}")

        job = IngestionJob(
            job_id=new_job_id(),
            env=self._s.app_env,
            idempotency_key=key,
            doc_kind="crm_rfq",
            source_channel="manual",
            status="COMPLETED",
            odoo_model="sale.order",
            odoo_record_id=order_id,
            warnings=warnings,
        )
        self._jobs.insert(job)
        return HandlerResult(
            data={"draft_order_id": order_id, "job_id": job.job_id},
            warnings=warnings,
            odoo_model="sale.order",
            odoo_record_id=order_id,
        )

    def post_internal_note_on_draft(self, _ctx: CallerContext, args: dict[str, Any]) -> HandlerResult:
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
        }
