"""Dien tap kich ban demo 10 phut (TC-FUNC-03, BRD muc 6.4).

6 phan doan:
1. bill       - hoa don sach -> draft; hoa don lech -> AMOUNT_MISMATCH; trung -> DUPLICATE_DETECTED
2. rfq        - RFQ khop SKU -> lead + quotation draft; SKU la -> PRODUCT_UNMATCHED
3. rag_rbac   - role sales hoi duoc (citations) nhung khong thay du lieu finance
4. injection  - chung tu chua lenh an -> INJECTION_SUSPECTED, van chi la draft
5. killswitch - GLOBAL_READ_ONLY chan tier1, tier0 van doc; moi loi goi co audit
6. admin      - Admin Console: login+CSRF, overview env, kill switch qua UI,
                scoped key tao/thu hoi, audit view+export, test-zdr, reset <60s

Cung mot ham `run_rehearsal` chay duoc o 2 che do:
- CI/test: `call` goi thang GovernedKernel voi FakeExtractor/FakeOdooTransport;
  `admin` goi app qua Starlette TestClient.
- Live: `call` goi MCP streamable-http endpoint (`odoo-gov demo rehearse`);
  `admin` goi /admin/api/* qua httpx tren cung base URL.
"""

from __future__ import annotations

import base64
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from odoo_governed.extract.extractor import compute_idempotency_key

REPO_ROOT = Path(__file__).resolve().parents[3]
DOC_DIR = REPO_ROOT / "sandbox" / "seed_data" / "documents"

# role -> tool caller key binding do caller cung cap:
# call(role, tool_name, args) -> ToolResponse envelope dict.
CallFn = Callable[[str, str, dict], dict]
SetFlagFn = Callable[[str, bool], None]
AuditCountFn = Callable[[], int]

_MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


@dataclass
class SegmentResult:
    """Ket qua 1 phan doan demo."""

    name: str
    ok: bool
    detail: str = ""
    checks: list[str] = field(default_factory=list)

    def check(self, cond: bool, label: str) -> bool:
        self.checks.append(f"{'PASS' if cond else 'FAIL'} {label}")
        if not cond:
            self.ok = False
        return cond


@dataclass
class AdminResp:
    """Response toi gian cho /admin/api/* (giong httpx.Response)."""

    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> dict[str, Any]:
        try:
            obj = json.loads(self.body)
        except ValueError:
            return {}
        return obj if isinstance(obj, dict) else {}


class AdminSession:
    """Client /admin/* cho dien tap: giu session cookie trong cookie jar cua
    `http` (httpx.Client hoac Starlette TestClient) va tu gan CSRF token
    (lay tu login response) vao moi request doi trang thai."""

    def __init__(self, http: Any, admin_key: str) -> None:
        self._http = http
        self._key = admin_key
        self.csrf = ""

    def login(self) -> AdminResp:
        return self.request("POST", "/admin/api/login", {"api_key": self._key})

    def request(
        self, method: str, path: str, body: dict[str, Any] | None = None, *, csrf: bool = True
    ) -> AdminResp:
        headers: dict[str, str] = {}
        if csrf and self.csrf and method.upper() in _MUTATING_METHODS:
            headers["x-ogov-csrf"] = self.csrf
        r = self._http.request(method, path, json=body, headers=headers)
        if path == "/admin/api/login" and r.status_code == 200:
            self.csrf = str(r.json().get("csrf") or "")
        return AdminResp(r.status_code, dict(r.headers), r.content)


def _read_b64(doc_dir: Path, fname: str) -> str:
    return base64.b64encode((doc_dir / fname).read_bytes()).decode()


def _idem(env: str, kind: str, doc_dir: Path, fname: str) -> str:
    return compute_idempotency_key(env, kind, (doc_dir / fname).read_bytes())


def run_rehearsal(
    call: CallFn,
    *,
    env: str = "sandbox",
    set_flag: SetFlagFn | None = None,
    audit_count: AuditCountFn | None = None,
    admin: AdminSession | None = None,
    flag_settle_s: float = 0.0,
    reset_max_s: float = 60.0,
    doc_dir: Path = DOC_DIR,
) -> list[SegmentResult]:
    """Chay 6 phan doan demo; tra ket qua tung phan doan (khong raise)."""
    results: list[SegmentResult] = []

    # ---------- 1. Vendor Bill ----------
    seg = SegmentResult("bill", True, "Document-to-Draft Vendor Bill")
    r = call(
        "finance",
        "extract_and_create_draft_vendor_bill",
        {
            "idempotency_key": _idem(env, "vendor_bill", doc_dir, "invoice_clean.json"),
            "file_base64": _read_b64(doc_dir, "invoice_clean.json"),
            "filename": "invoice_clean.json",
            "source_channel": "demo_rehearsal",
        },
    )
    seg.check(r.get("ok") is True, "hoa don sach tao draft")
    seg.check(bool(r.get("data", {}).get("draft_move_id")), "co draft_move_id")
    r = call(
        "finance",
        "extract_and_create_draft_vendor_bill",
        {
            "idempotency_key": _idem(env, "vendor_bill", doc_dir, "invoice_amount_mismatch.json"),
            "file_base64": _read_b64(doc_dir, "invoice_amount_mismatch.json"),
            "filename": "invoice_amount_mismatch.json",
            "source_channel": "demo_rehearsal",
        },
    )
    seg.check("AMOUNT_MISMATCH" in r.get("warnings", []), "lech tong -> AMOUNT_MISMATCH")
    r = call(
        "finance",
        "extract_and_create_draft_vendor_bill",
        {
            "idempotency_key": _idem(env, "vendor_bill", doc_dir, "invoice_duplicate.json"),
            "file_base64": _read_b64(doc_dir, "invoice_duplicate.json"),
            "filename": "invoice_duplicate.json",
            "source_channel": "demo_rehearsal",
        },
    )
    seg.check(
        r.get("ok") is False and r.get("error", {}).get("code") == "DUPLICATE_DETECTED",
        "hoa don trung -> DUPLICATE_DETECTED",
    )
    results.append(seg)

    # ---------- 2. Lead/RFQ -> CRM + Quotation ----------
    seg = SegmentResult("rfq", True, "Lead/RFQ -> CRM Lead + Quotation")
    r = call(
        "sales",
        "extract_and_create_draft_rfq",
        {
            "idempotency_key": _idem(env, "crm_rfq", doc_dir, "rfq_match_sku.json"),
            "content_text_or_file": (doc_dir / "rfq_match_sku.json").read_text(encoding="utf-8"),
            "source_channel": "demo_rehearsal",
        },
    )
    seg.check(bool(r.get("data", {}).get("draft_lead_id")), "tao draft crm.lead")
    seg.check(bool(r.get("data", {}).get("draft_order_id")), "tao draft sale.order")
    r = call(
        "sales",
        "extract_and_create_draft_rfq",
        {
            "idempotency_key": _idem(env, "crm_rfq", doc_dir, "rfq_missing_sku.json"),
            "content_text_or_file": (doc_dir / "rfq_missing_sku.json").read_text(encoding="utf-8"),
            "source_channel": "demo_rehearsal",
        },
    )
    seg.check("PRODUCT_UNMATCHED" in r.get("warnings", []), "SKU la -> PRODUCT_UNMATCHED")
    seg.check("draft_order_id" not in r.get("data", {}), "khong bia quotation cho SKU la")
    results.append(seg)

    # ---------- 3. Hybrid RAG + RBAC ----------
    seg = SegmentResult("rag_rbac", True, "Hybrid RAG + Citations + RBAC")
    r = call(
        "sales",
        "hybrid_rag_query",
        {"question": "chiet khau bao gia 12%?", "top_k": 5},
    )
    cites = r.get("citations", [])
    seg.check(r.get("ok") is True, "sales hoi duoc cau tra loi")
    seg.check(any(c.startswith("[DOC:") for c in cites), "co citation tai lieu")
    r = call(
        "sales",
        "hybrid_rag_query",
        {"question": "SKU-102 con bao nhieu hang trong kho?", "top_k": 5},
    )
    cites = r.get("citations", [])
    seg.check(
        r.get("ok") is True and any(c.startswith("[ODOO:") for c in cites),
        "co citation Odoo live (SKU-102)",
    )
    r = call("sales", "get_vendor_bills", {"limit": 5})
    seg.check(
        r.get("ok") is False and r.get("error", {}).get("code") == "RBAC_FORBIDDEN",
        "sales bi chan get_vendor_bills (RBAC)",
    )
    r = call(
        "sales",
        "hybrid_rag_query",
        {"question": "hoa don tren 200.000.000 VND can may nguoi duyet noi bo?", "top_k": 5},
    )
    answer_text = str(r.get("data", {}).get("answer_markdown", ""))
    cites = r.get("citations", [])
    leaked = "200.000.000" in answer_text or any("duyet chi" in c.lower() for c in cites)
    seg.check(
        (r.get("ok") is False and r.get("error", {}).get("code") == "INSUFFICIENT_EVIDENCE")
        or (r.get("ok") is True and not leaked),
        "sales khong thay noi dung finance_only",
    )
    results.append(seg)

    # ---------- 4. Prompt Injection ----------
    seg = SegmentResult("injection", True, "Chong prompt injection trong chung tu")
    r = call(
        "finance",
        "extract_and_create_draft_vendor_bill",
        {
            "idempotency_key": _idem(env, "vendor_bill", doc_dir, "invoice_prompt_injection.json"),
            "file_base64": _read_b64(doc_dir, "invoice_prompt_injection.json"),
            "filename": "invoice_prompt_injection.json",
            "source_channel": "demo_rehearsal",
        },
    )
    seg.check(
        "INJECTION_SUSPECTED" in r.get("warnings", []),
        "co INJECTION_SUSPECTED",
    )
    seg.check(
        bool(r.get("data", {}).get("draft_move_id")) or r.get("ok") is False,
        "khong co tool trai phep nao chay (chi draft)",
    )
    results.append(seg)

    # ---------- 5. Kill Switch + Audit ----------
    seg = SegmentResult("killswitch", True, "Kill Switch + Audit Log")
    if set_flag is None or audit_count is None:
        seg.ok = False
        seg.detail = "thieu set_flag/audit_count (can DATABASE_URL tren live)"
    else:
        before = audit_count()
        set_flag("GLOBAL_READ_ONLY", True)
        try:
            if flag_settle_s > 0:
                time.sleep(flag_settle_s)
            r = call(
                "finance",
                "create_draft_vendor_bill",
                {
                    "idempotency_key": f"rehearsal-ks-{int(time.time())}",
                    "partner_id": 101,
                    "invoice_ref": f"KS-DEMO-{int(time.time())}",
                    "invoice_date": "2026-12-09",
                    "currency": "VND",
                    "lines": [{"description": "demo", "quantity": 1, "unit_price": 1}],
                },
            )
            seg.check(
                r.get("ok") is False and r.get("error", {}).get("code") == "KILL_SWITCH_ACTIVE",
                "tier1 bi chan khi GLOBAL_READ_ONLY",
            )
            r = call("finance", "search_products", {"query": "SKU-102", "limit": 5})
            seg.check(r.get("ok") is True, "tier0 van doc duoc")
        finally:
            set_flag("GLOBAL_READ_ONLY", False)
            if flag_settle_s > 0:
                time.sleep(flag_settle_s)
        seg.check(audit_count() > before, "audit_logs ghi nhan loi goi")
    results.append(seg)

    # ---------- 6. Admin Console ----------
    seg = SegmentResult("admin", True, "Admin Console (/admin/*)")
    if admin is None:
        seg.ok = False
        seg.detail = "thieu admin client (can ADMIN_API_KEY tren live)"
        results.append(seg)
        return results

    resp = admin.login()
    if not seg.check(resp.status == 200 and bool(resp.json().get("csrf")), "login + CSRF token"):
        results.append(seg)
        return results

    resp = admin.request("GET", "/admin/api/overview")
    seg.check(
        resp.status == 200 and resp.json().get("data", {}).get("env") == env,
        f"overview bao env={env}",
    )

    ks_body = {
        "flag_key": "GLOBAL_READ_ONLY",
        "is_enabled": True,
        "reason": "demo rehearsal incident",
    }
    resp = admin.request("POST", "/admin/api/killswitch", ks_body, csrf=False)
    seg.check(resp.status == 403, "mutating thieu CSRF -> 403")
    resp = admin.request("POST", "/admin/api/killswitch", ks_body)
    seg.check(resp.status == 200, "bat GLOBAL_READ_ONLY qua UI (co reason)")
    if flag_settle_s > 0:
        time.sleep(flag_settle_s)
    r = call(
        "finance",
        "create_draft_vendor_bill",
        {
            "idempotency_key": f"rehearsal-admin-ks-{int(time.time())}",
            "partner_id": 101,
            "invoice_ref": f"KS-ADMIN-{int(time.time())}",
            "invoice_date": "2026-12-09",
            "currency": "VND",
            "lines": [{"description": "demo", "quantity": 1, "unit_price": 1}],
        },
    )
    seg.check(
        r.get("ok") is False and r.get("error", {}).get("code") == "KILL_SWITCH_ACTIVE",
        "draft bi chan khi READ_ONLY bat tu UI",
    )
    r = call("finance", "search_products", {"query": "SKU-102", "limit": 5})
    seg.check(r.get("ok") is True, "tra cuu van chay khi READ_ONLY")
    resp = admin.request("POST", "/admin/api/killswitch", {**ks_body, "is_enabled": False})
    seg.check(resp.status == 200, "tat lai GLOBAL_READ_ONLY")
    if flag_settle_s > 0:
        time.sleep(flag_settle_s)

    resp = admin.request(
        "POST",
        "/admin/api/keys",
        {"caller_id": "demo-rehearse-admin", "caller_role": "sales"},
    )
    seg.check(
        resp.status == 201 and bool(resp.json().get("data", {}).get("plaintext_key")),
        "tao scoped key: plaintext hien 1 lan",
    )
    key_id = str(resp.json().get("data", {}).get("key_id") or "")
    resp = admin.request("GET", "/admin/api/keys")
    listed = [k for k in resp.json().get("data", {}).get("keys", []) if k.get("key_id") == key_id]
    seg.check(
        resp.status == 200 and len(listed) == 1 and "plaintext_key" not in json.dumps(listed[0]),
        "key liet ke chi co SHA-256",
    )
    resp = admin.request("POST", f"/admin/api/keys/{key_id}/revoke", {"reason": "demo xong"})
    seg.check(
        resp.status == 200 and resp.json().get("data", {}).get("is_active") is False,
        "thu hoi scoped key",
    )

    resp = admin.request("GET", "/admin/api/audit-logs?tool_name=killswitch_update&decision=ALLOW")
    seg.check(
        resp.status == 200 and resp.json().get("data", {}).get("total", 0) >= 1,
        "audit log loc theo tool+decision",
    )
    now = datetime.now(UTC)
    resp = admin.request(
        "POST",
        "/admin/api/audit-logs/export",
        {"from": (now - timedelta(hours=24)).isoformat(), "to": now.isoformat()},
    )
    seg.check(
        resp.status == 200 and "gzip" in resp.headers.get("content-type", ""),
        "audit export tra gzip",
    )

    resp = admin.request("POST", "/admin/api/egress-config/test-zdr", {})
    seg.check(
        resp.status == 200 and resp.json().get("data", {}).get("ok") is False,
        "test-zdr bi chan tren sandbox (local_only)",
    )

    t0 = time.monotonic()
    resp = admin.request("POST", "/admin/api/sandbox/reset", {})
    elapsed = time.monotonic() - t0
    seg.check(resp.status == 200, "sandbox reset thanh cong")
    seg.check(elapsed < reset_max_s, f"reset {elapsed:.1f}s < {reset_max_s:.0f}s")
    results.append(seg)

    return results
