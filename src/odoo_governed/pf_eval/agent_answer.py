"""Cau noi agent LangGraph (P4-2) vao eval runner (P4-3).

`make_answer_fn(service, key_store, user_map)` tra ve `AnswerFunction` ma
`pf_eval.runner.run_eval` goi voi (EvalQuestion, PfDataSource).

Moi cau hoi eval chay tren thread rieng `eval-<q.id>` cua scoped key user -
van qua day du agent (LLM ZDR, tool pf_* qua kernel, CitationVerifier). Lenh
ghi de xuat KHONG BAO GIO duoc xac nhan boi eval: kind="confirm" -> abstain.

Citations Odoo (`[ODOO: pf.transaction#id (note) @ ts]`) duoc map ve seed
`ref` (a-tx-016, a-wallet, a-budget) ma runner cham diem:
- pf.transaction: ref nhung trong note dang `[<ref>] ...` (xem odoo_seed_pf).
- pf.wallet     : map theo ten vi -> ref qua ds.wallets(user).
- pf.budget     : ref chuan `<user>-budget` qua ds.budget(user).
Record khong map duoc ref -> bo qua (khong cite bia).
"""

from __future__ import annotations

import re
from typing import Any

from odoo_governed.agent.service import AgentService
from odoo_governed.agent.sessions import ResolvedChatSession
from odoo_governed.auth.keys import hash_api_key
from odoo_governed.errors import ErrorCode, GovernedError
from odoo_governed.pf_eval.manifest import EvalQuestion
from odoo_governed.pf_eval.runner import AgentAnswer, AnswerFunction, Citation
from odoo_governed.pf_eval.source import TX_REF_RE, PfDataSource

# [ODOO: model#id (display) @ iso] - display co the trong.
_ODOO_CITE_RE = re.compile(r"\[ODOO:\s*([a-z][a-z0-9_.]*)#(\d+)\s*(?:\((.*?)\))?\s*@[^\]]*\]")
_NUM_RE = re.compile(r"-?\d[\d.,]*")


def _last_number(text: str) -> float | None:
    """So cuoi trong cau tra loi (thuong la gia tri tien, sau cac so ngay/thang)."""
    matches = _NUM_RE.findall(text or "")
    if not matches:
        return None
    return float(matches[-1].replace(",", "").replace(".", ""))


def _citations_to_refs(citations: list[str], ds: PfDataSource, user: str) -> list[Citation]:
    """Map citation Odoo-id -> seed ref; bo qua record khong map duoc."""
    out: list[Citation] = []
    wallet_by_name: dict[str, str] | None = None
    for cite in citations:
        m = _ODOO_CITE_RE.search(cite)
        if not m:
            continue
        model, _rid, display = m.group(1), m.group(2), m.group(3) or ""
        if model == "pf.transaction":
            r = TX_REF_RE.search(display)
            if r:
                out.append(Citation(model, r.group(1)))
        elif model == "pf.wallet":
            if wallet_by_name is None:
                try:
                    wallet_by_name = {
                        str(w.get("name")): str(w.get("ref")) for w in ds.wallets(user) if w.get("ref")
                    }
                except Exception:
                    wallet_by_name = {}
            ref = wallet_by_name.get(display.strip())
            if ref:
                out.append(Citation(model, ref))
        elif model == "pf.budget":
            try:
                b = ds.budget(user)
            except Exception:
                b = None
            if b and b.get("ref"):
                out.append(Citation(model, str(b["ref"])))
        # model khac: khong co cach map seed ref -> bo qua.
    return out


def _session_for(scoped_key: str, record: Any) -> ResolvedChatSession:
    from datetime import UTC, datetime, timedelta

    return ResolvedChatSession(
        scoped_key=scoped_key,
        scoped_key_id=record.key_id,
        caller_id=record.caller_id,
        csrf="",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )


def make_answer_fn(
    *,
    service: AgentService,
    key_store: Any,
    user_map: dict[str, str],
) -> AnswerFunction:
    """Dung AnswerFunction cho run_eval: eval user ("A"/"B") -> scoped key.

    `user_map` anh xa key gia lap trong manifest (vd "A") -> scoped key
    plaintext cua user do tren Odoo sandbox. Isolation la that: key_id lay
    tu KeyStore, agent chi thay du lieu key do mo duoc.
    """

    def fn(q: EvalQuestion, ds: PfDataSource) -> AgentAnswer:
        scoped_key = user_map.get(q.user)
        if not scoped_key:
            return AgentAnswer(text=f"khong co scoped key cho user {q.user}", abstained=True)
        record = key_store.lookup(hash_api_key(scoped_key))
        if record is None or not record.is_active:
            raise GovernedError(ErrorCode.AUTH_DENIED, "Scoped key eval khong hop le")
        session = _session_for(scoped_key, record)
        result = service.chat(session, q.question, thread_slug=f"eval-{q.id}")
        if result.kind in ("confirm", "disabled", "error"):
            # De xuat ghi -> eval khong xac nhan; chua bat LLM -> abstain.
            return AgentAnswer(text=result.text, abstained=True)
        refs = _citations_to_refs(result.citations, ds, q.user)
        # Bo citation khoi text truoc khi boc so (timestamp/id trong citation
        # khong phai gia tri tra loi).
        clean = _ODOO_CITE_RE.sub("", result.text)
        return AgentAnswer(
            text=result.text,
            abstained=result.abstained,
            value=None if result.abstained else _last_number(clean),
            citations=refs,
        )

    return fn
