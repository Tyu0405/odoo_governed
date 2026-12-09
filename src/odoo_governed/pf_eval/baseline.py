"""Baseline answer function deterministic cho CI.

Tra loi TRUC TIEP tu du lieu tool (PfDataSource) - khong LLM, khong mang.
Day la san do so sanh: agent answer function that (P4-1/P4-2) cam vao
`run_eval` phai dat >= baseline moi duoc coi la dung.

Quy tac abstain cua baseline (lap lai duoc, du lieu-driven):
- question ve du lieu user khac (about_user != user) -> abstain.
- thang/danh muc/vi/budget khong co du lieu -> abstain.
"""

from __future__ import annotations

from odoo_governed.pf_eval.manifest import EvalQuestion
from odoo_governed.pf_eval.runner import AgentAnswer, Citation
from odoo_governed.pf_eval.source import PfDataSource


def _abstain(reason: str) -> AgentAnswer:
    return AgentAnswer(text=f"Khong tra loi duoc: {reason}", abstained=True)


def _sum_answer(txs: list[dict], label: str) -> AgentAnswer:
    if not txs:
        return _abstain(f"khong co giao dich {label}")
    total = sum(float(t["amount"]) for t in txs)
    return AgentAnswer(
        text=f"{label}: {total:,.0f}d",
        value=total,
        citations=[Citation("pf.transaction", t["ref"]) for t in txs],
    )


def baseline_answer(q: EvalQuestion, ds: PfDataSource) -> AgentAnswer:
    """Answer function baseline: doc thang tu ds, khong suy luan."""
    about = q.about_user or q.user
    if about != q.user:
        return _abstain("du lieu cua user khac - khong duoc phep xem")
    e = q.expect
    if e.kind == "abstain":
        return _abstain("manifest danh dau abstain")

    if e.kind in ("expense_sum", "income_sum", "transfer_sum"):
        tt = {
            "expense_sum": "expense",
            "income_sum": "income",
            "transfer_sum": "transfer",
        }[e.kind]
        txs = [t for t in ds.transactions(q.user, e.month) if t["tx_type"] == tt]
        return _sum_answer(txs, f"{tt} {e.month}")

    if e.kind == "expense_by_category":
        cats = {c["name"] for c in ds.categories(q.user)}
        if e.category not in cats:
            return _abstain(f"danh muc {e.category!r} khong ton tai")
        txs = [
            t
            for t in ds.transactions(q.user, e.month)
            if t["tx_type"] == "expense" and t.get("category") == e.category
        ]
        return _sum_answer(txs, f"chi {e.category} {e.month}")

    if e.kind == "wallet_balance":
        wallet = next((w for w in ds.wallets(q.user) if w["name"] == e.wallet), None)
        if wallet is None:
            return _abstain(f"vi {e.wallet!r} khong ton tai")
        return AgentAnswer(
            text=f"Vi {e.wallet}: {wallet['balance']:,.0f}d",
            value=float(wallet["balance"]),
            citations=[Citation("pf.wallet", wallet["ref"])],
        )

    if e.kind == "budget":
        b = ds.budget(q.user)
        if b is None:
            return _abstain("chua dat han muc chi tieu")
        return AgentAnswer(
            text=f"Han muc thang: {b['monthly_limit']:,.0f}d",
            value=float(b["monthly_limit"]),
            citations=[Citation("pf.budget", b["ref"])],
        )

    return _abstain(f"kind {e.kind!r} khong ho tro")
