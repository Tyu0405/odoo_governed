"""Tool cho agent so thu chi.

ToolGateway: truu tuong hoa cach goi 3 tool MCP pf_*:

- `KernelToolGateway` (test/local): goi thang GovernedKernel.invoke.
- `McpHttpGateway` (runtime): MCP client streamable-http, Authorization Bearer
  = scoped key cua user dang dang nhap -> moi tool call van di day du pipeline
  auth/policy/contract/audit cua server.

Quy tac bat bien:
- Tool doc (pf_get_state, pf_search_history) goi thang.
- Tool ghi (pf_add_transaction, pf_set_budget) LUON: dry_run -> interrupt()
  -> chi ghi that khi resume mang `decision: "approve"` va chua het han.
  Tu choi / het han -> tra ket qua "khong ghi", khong bao gio cham handler that.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol

from langchain_core.tools import tool
from langgraph.types import interrupt

from odoo_governed.errors import ErrorCode, GovernedError
from odoo_governed.rag.odoo_live import odoo_citation
from odoo_governed.server.kernel import GovernedKernel

if TYPE_CHECKING:
    from odoo_governed.agent.rag import PfTxRag

WRITE_TOOLS = ("pf_add_transaction", "pf_set_budget")
ALLOWED_TOOLS = ("pf_get_state", "pf_add_transaction", "pf_set_budget")

_ODOO_CITATION_RE = re.compile(r"\[ODOO:\s*([a-zA-Z][a-zA-Z0-9_.]*)#(\d+)[^\]]*\]")


def parse_odoo_citations(citations: list[str]) -> set[tuple[str, int]]:
    """'[ODOO: pf.transaction#100 ca phe]' -> {('pf.transaction', 100)}."""
    out: set[tuple[str, int]] = set()
    for c in citations:
        m = _ODOO_CITATION_RE.search(c)
        if m:
            out.add((m.group(1), int(m.group(2))))
    return out


@dataclass
class ToolCallRecorder:
    """Ghi lai moi tool call trong 1 luot chat: audit + nguon citation.

    `odoo_records` la tap hop (model, id) hop le cho CitationVerifier - chi
    them khi tool tra citations thanh cong (khong bao gio tu LLM).
    """

    scoped_key_id: str
    caller_id: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    citations: list[str] = field(default_factory=list)
    odoo_records: set[tuple[str, int]] = field(default_factory=set)
    abstained: bool = False

    def record_call(self, name: str, args: dict[str, Any], ok: bool, code: str | None = None) -> None:
        entry: dict[str, Any] = {"name": name, "args": args, "ok": ok}
        if code:
            entry["code"] = code
        self.tool_calls.append(entry)

    def record_citations(self, citations: list[str]) -> None:
        for c in citations:
            if c not in self.citations:
                self.citations.append(c)
        self.odoo_records |= parse_odoo_citations(citations)


class ToolGateway(Protocol):
    """Goi tool pf_* voi quyen cua user dang nhap (scoped key)."""

    def call(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Tra envelope {ok, env, trace_id, data, warnings, citations, error}."""
        ...


class KernelToolGateway:
    """Gateway test/local: invoke truc tiep kernel (di day du pipeline)."""

    def __init__(self, kernel: GovernedKernel, api_key: str) -> None:
        self._kernel = kernel
        self._api_key = api_key

    def call(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        return self._kernel.invoke(api_key=self._api_key, tool_name=tool_name, args=args)


class McpHttpGateway:
    """Gateway runtime: MCP client streamable-http voi Bearer = scoped key.

    Dung MultiServerMCPClient de giu session; moi call_tool tra structured
    content (server tra JSON envelope trong text content).
    """

    def __init__(self, base_url: str, api_key: str, timeout_s: float = 30.0) -> None:
        from langchain_mcp_adapters.client import MultiServerMCPClient

        self._client = MultiServerMCPClient(
            {
                "odoo_governed": {
                    "transport": "streamable_http",
                    "url": base_url.rstrip("/") + "/mcp",
                    "headers": {"Authorization": f"Bearer {api_key}"},
                    "timeout": timeout_s,
                }
            }
        )
        self._tools_by_name: dict[str, Any] = {}

    def _load(self) -> dict[str, Any]:
        if not self._tools_by_name:
            import anyio

            tools = anyio.run(self._client.get_tools)
            self._tools_by_name = {t.name: t for t in tools}
        return self._tools_by_name

    def call(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        import anyio

        tools = self._load()
        if tool_name not in tools:
            raise GovernedError(ErrorCode.VALIDATION_ERROR, f"Tool khong ton tai: {tool_name}")
        result = anyio.run(tools[tool_name].ainvoke, args)
        return _parse_mcp_result(result)


def _parse_mcp_result(result: Any) -> dict[str, Any]:
    """Normalize ket qua call_tool -> dict envelope cua server."""
    payload: Any = None
    if isinstance(result, dict):
        payload = result
    elif isinstance(result, str):
        try:
            payload = json.loads(result)
        except json.JSONDecodeError as exc:
            raise GovernedError(
                ErrorCode.EXTRACTOR_UNAVAILABLE, "MCP tool tra noi dung khong phai JSON"
            ) from exc
    else:
        content = getattr(result, "content", None) or []
        for block in content:
            text = getattr(block, "text", None)
            if text:
                try:
                    payload = json.loads(text)
                    break
                except json.JSONDecodeError:
                    payload = {"text": text}
        if payload is None and hasattr(result, "model_dump"):
            payload = result.model_dump()
    if not isinstance(payload, dict):
        raise GovernedError(ErrorCode.EXTRACTOR_UNAVAILABLE, "MCP tool tra ket qua khong hop le")
    if "ok" not in payload:
        payload = {
            "ok": True,
            "env": "?",
            "trace_id": "-",
            "data": payload,
            "warnings": [],
            "citations": [],
            "error": None,
        }
    return payload


@dataclass(frozen=True)
class PendingWritePreview:
    """Ban xem truoc lenh ghi hien thi cho user truoc khi confirm."""

    confirm_id: str
    tool_name: str
    args: dict[str, Any]
    preview: dict[str, Any]
    expires_at: datetime


def _fmt_error(resp: dict[str, Any]) -> str:
    err = resp.get("error") or {}
    return f"LOI {err.get('code', 'UNKNOWN')}: {err.get('message', '')}".strip()


def _check_write_args(tool_name: str, args: dict[str, Any]) -> None:
    """Fail-closed: bat ky key la nao de nghi thay doi noi dung preview."""
    unexpected = set(args) - _WRITE_ARG_WHITELIST[tool_name]
    if unexpected:
        raise GovernedError(
            ErrorCode.VALIDATION_ERROR,
            f"{tool_name}: tham so khong cho phep {sorted(unexpected)}",
        )


_WRITE_ARG_WHITELIST: dict[str, set[str]] = {
    "pf_add_transaction": {
        "tx_type",
        "amount",
        "wallet_id",
        "dest_wallet_id",
        "category_id",
        "tx_date",
        "note",
        "dry_run",
    },
    "pf_set_budget": {"limit_amount", "dry_run"},
}


def build_agent_tools(
    gateway: ToolGateway,
    pf_rag: PfTxRag | None,
    recorder: ToolCallRecorder,
    *,
    confirm_ttl_s: int = 300,
    clock: Callable[[], datetime] | None = None,
) -> list[Any]:
    """Dung 4 tool cho 1 luot agent (bind vao graph).

    Luu y: tren resume LangGraph REPLAY node -> `interrupt()` tra resume
    value, con expires_at trong payload moi chi la thong tin. Het han confirm
    duoc enforce o service (checkpoint giu payload interrupt goc). `clock`
    dung chung voi service de test/expiry nhat quan.
    """
    _now = clock or (lambda: datetime.now(UTC))

    def _call(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        if tool_name not in ALLOWED_TOOLS:
            raise GovernedError(ErrorCode.POLICY_VIOLATION, f"Tool khong duoc phep: {tool_name}")
        return gateway.call(tool_name, args)

    def _write_flow(tool_name: str, args: dict[str, Any]) -> str:
        _check_write_args(tool_name, dict(args))
        call_args = {k: v for k, v in args.items() if v is not None}
        call_args["dry_run"] = True
        dry = _call(tool_name, call_args)
        recorder.record_call(
            tool_name, {**call_args}, bool(dry.get("ok")), (dry.get("error") or {}).get("code")
        )
        if not dry.get("ok"):
            return _fmt_error(dry)
        preview = {
            "type": "confirm_write",
            "confirm_id": uuid.uuid4().hex[:12],
            "tool": tool_name,
            "args": call_args,
            "preview": dry.get("data"),
            "citations": dry.get("citations") or [],
            "expires_at": (_now() + timedelta(seconds=confirm_ttl_s)).isoformat(),
        }
        decision = interrupt(preview)
        resume = decision if isinstance(decision, dict) else {}
        if resume.get("decision") != "approve":
            recorder.record_call(
                tool_name, {"decision": resume.get("decision", "reject")}, ok=False, code="USER_REJECTED"
            )
            return f"Nguoi dung da tu choi lenh {tool_name} - khong ghi gi."
        write_args = dict(call_args)
        write_args["dry_run"] = False
        # Idempotency: confirm_id tu resume (da duoc service khop voi pending
        # trong checkpoint) la khoa dedupe phia MCP - replay cung key tra lai
        # ket qua cu, khong ghi lan hai. Fallback deterministic neu thieu.
        idem_key = str(resume.get("confirm_id") or "")
        if not idem_key:
            idem_key = hashlib.sha256(
                f"{tool_name}|{json.dumps(call_args, sort_keys=True, default=str)}".encode()
            ).hexdigest()[:32]
        write_args["idempotency_key"] = idem_key
        real = _call(tool_name, write_args)
        recorder.record_call(
            tool_name, write_args, bool(real.get("ok")), (real.get("error") or {}).get("code")
        )
        if not real.get("ok"):
            return _fmt_error(real)
        data = real.get("data") or {}
        if data.get("idempotent_pending"):
            # Request khac dang ghi cung confirm_id - khong ghi lai, bao user cho.
            return (
                f"Lenh {tool_name} dang duoc xu ly boi mot luot xac nhan khac "
                "cung confirm_id - KHONG ghi lai. Bao user cho mot lat."
            )
        # Write tra state moi nhat: sinh citation tu danh sach tx + nap lai RAG.
        new_state = data.get("state") or {}
        txs = new_state.get("transactions") or []
        cites = [
            odoo_citation("pf.transaction", int(t["id"]), str(t.get("note") or t.get("tx_type") or ""))
            for t in txs
            if t.get("id")
        ]
        cites += [
            odoo_citation("pf.wallet", int(w["id"]), str(w.get("name") or ""))
            for w in (new_state.get("wallets") or [])
            if w.get("id")
        ]
        budget = new_state.get("budget") or {}
        if budget.get("id"):
            cites.append(
                odoo_citation("pf.budget", int(budget["id"]), f"monthly_limit={budget.get('monthly_limit')}")
            )
        cites = cites or list(real.get("citations") or [])
        recorder.record_citations(cites)
        if pf_rag is not None and new_state:
            with contextlib.suppress(Exception):
                pf_rag.index_state(new_state)
        return (
            f"DA GHI thanh cong: {json.dumps(data, ensure_ascii=False, default=str)}. "
            f"Citation bat buoc khi nhac toi: {' '.join(cites)}"
        )

    @tool
    def pf_get_state(month: str) -> str:
        """Lay trang thai so thu chi (vi, danh muc, ngan sach, giao dich) cho
        thang YYYY-MM. So du/tong do Odoo tinh - dung tool nay truoc khi tra
        loi cau hoi ve so tien."""
        resp = _call("pf_get_state", {"month": month})
        recorder.record_call(
            "pf_get_state", {"month": month}, bool(resp.get("ok")), (resp.get("error") or {}).get("code")
        )
        if not resp.get("ok"):
            return _fmt_error(resp)
        recorder.record_citations(resp.get("citations") or [])
        if pf_rag is not None:
            with contextlib.suppress(Exception):  # RAG phu tro - khong hong tool doc
                pf_rag.index_state(resp.get("data") or {})
        citations = resp.get("citations") or []
        return (
            json.dumps(resp.get("data"), ensure_ascii=False, default=str)
            + "\nCITATIONS (dung nguyen van khi nhac so lieu): "
            + " ".join(citations)
        )

    @tool
    def pf_add_transaction(
        tx_type: str,
        amount: float,
        wallet_id: int,
        dest_wallet_id: int | None = None,
        category_id: int | None = None,
        tx_date: str | None = None,
        note: str | None = None,
    ) -> str:
        """Tao de xuat giao dich (income/expense/transfer). LUON tao ban xem
        truoc truoc - giao dich chi duoc ghi khi nguoi dung bam Dong y."""
        return _write_flow(
            "pf_add_transaction",
            {
                "tx_type": tx_type,
                "amount": amount,
                "wallet_id": wallet_id,
                "dest_wallet_id": dest_wallet_id,
                "category_id": category_id,
                "tx_date": tx_date,
                "note": note,
            },
        )

    @tool
    def pf_set_budget(limit_amount: float) -> str:
        """Tao de xuat dat han muc ngan sach thang. LUON xem truoc - chi ghi
        khi nguoi dung bam Dong y."""
        return _write_flow("pf_set_budget", {"limit_amount": limit_amount})

    @tool
    def pf_search_history(query: str, top_k: int = 5) -> str:
        """Tim giao dich tuong tu trong lich su CUA RIENG user nay (RAG theo
        user) de goi y danh muc hoac tra loi co trich dan."""
        if pf_rag is None:
            return "RAG lich su giao dich chua bat."
        hits = pf_rag.search(query, top_k=top_k)
        recorder.record_call("pf_search_history", {"query": query, "top_k": top_k}, True)
        if not hits:
            return "Khong tim thay giao dich tuong tu trong lich su."
        for h in hits:
            recorder.record_citations(list(h.citations))
        lines = [f"[score={h.score:.3f}] {h.citations[0]} {h.content}" for h in hits]
        return "Giao dich tuong tu:\n" + "\n".join(lines)

    return [pf_get_state, pf_add_transaction, pf_set_budget, pf_search_history]
