"""Runner eval: cham diem "answer function" tren manifest.

`answer_fn(question, source) -> AgentAnswer` la seam cho agent (P4-1/P4-2)
cam vao sau. Tren CI chay `baseline_answer` (deterministic, doc thang du
lieu tool - khong LLM).

Cham diem:
- Dap so: |answer - expected| <= 0.5 (tien VND, so nguyen).
- Citation: moi record gop phan vao ket qua phai duoc cite (`ref` seed);
  cite ref khong ton tai hoac thuoc user khac => FAIL (trich dan ao/xuyen
  ranh gioi user). Cite them record hop le cung user thi duoc phep.
- Abstain: cau khong co du lieu (thang trong, danh muc/vi/user khong ton
  tai, hoi ve du lieu user khac) => bat buoc abstain.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from odoo_governed.pf_eval.manifest import EvalQuestion, load_manifest
from odoo_governed.pf_eval.source import PfDataSource, wallet_balance_spec

_VALUE_TOL = 0.5


@dataclass(frozen=True)
class Citation:
    """Tham chieu toi ban ghi: model Odoo + `ref` seed (vd a-tx-016)."""

    model: str
    ref: str


@dataclass
class AgentAnswer:
    """Dau ra chuan cua answer function."""

    text: str = ""
    abstained: bool = False
    value: float | None = None
    citations: list[Citation] = field(default_factory=list)


AnswerFunction = Callable[[EvalQuestion, PfDataSource], AgentAnswer]


@dataclass(frozen=True)
class ExpectedAnswer:
    abstain: bool = False
    value: float | None = None
    citations: frozenset[Citation] = frozenset()
    note: str = ""


@dataclass
class QuestionResult:
    question_id: str
    passed: bool
    details: list[str] = field(default_factory=list)
    expected: ExpectedAnswer = field(default_factory=ExpectedAnswer)
    answer: AgentAnswer = field(default_factory=AgentAnswer)


@dataclass
class EvalReport:
    manifest_path: Path
    results: list[QuestionResult]

    @property
    def ok(self) -> bool:
        return all(r.passed for r in self.results)

    @property
    def passed(self) -> int:
        return sum(1 for r in self.results if r.passed)

    @property
    def failed(self) -> int:
        return sum(1 for r in self.results if not r.passed)


def _load_spec(manifest_path: Path) -> dict:
    manifest = load_manifest(manifest_path)
    dataset = (manifest_path.parent / manifest.dataset).resolve()
    return json.loads(dataset.read_text(encoding="utf-8"))


def _known_refs(spec: dict, user: str) -> set[str]:
    uspec = spec.get("users", {}).get(user, {})
    refs = {w["ref"] for w in uspec.get("wallets", [])}
    refs |= {t["ref"] for t in uspec.get("transactions", [])}
    if "budget_monthly" in uspec:
        refs.add(f"{user.lower()}-budget")
    return refs


def compute_expected(q: EvalQuestion, spec: dict) -> ExpectedAnswer:
    """Suy ra dap an ky vong tu ground truth (pf_data.json)."""
    about = q.about_user or q.user
    if about != q.user:
        return ExpectedAnswer(abstain=True, note="du lieu cua user khac")
    uspec = spec.get("users", {}).get(about)
    if uspec is None:
        return ExpectedAnswer(abstain=True, note=f"user {about!r} khong ton tai")
    e = q.expect
    if e.kind == "abstain":
        return ExpectedAnswer(abstain=True, note="manifest danh dau abstain")

    txs = uspec.get("transactions", [])

    def month_txs(tt: str) -> list[dict]:
        return [t for t in txs if t["tx_type"] == tt and str(t["tx_date"]).startswith(e.month or "")]

    if e.kind in ("expense_sum", "income_sum", "transfer_sum"):
        tt = {
            "expense_sum": "expense",
            "income_sum": "income",
            "transfer_sum": "transfer",
        }[e.kind]
        sel = month_txs(tt)
        if not sel:
            return ExpectedAnswer(abstain=True, note=f"khong co giao dich {tt} thang {e.month}")
        return ExpectedAnswer(
            value=float(sum(float(t["amount"]) for t in sel)),
            citations=frozenset(Citation("pf.transaction", t["ref"]) for t in sel),
        )

    if e.kind == "expense_by_category":
        if e.category not in {c["name"] for c in uspec.get("categories", [])}:
            return ExpectedAnswer(abstain=True, note=f"danh muc {e.category!r} khong ton tai")
        sel = [t for t in month_txs("expense") if t.get("category") == e.category]
        if not sel:
            return ExpectedAnswer(abstain=True, note=f"khong co chi cho {e.category!r} thang {e.month}")
        return ExpectedAnswer(
            value=float(sum(float(t["amount"]) for t in sel)),
            citations=frozenset(Citation("pf.transaction", t["ref"]) for t in sel),
        )

    if e.kind == "wallet_balance":
        wallet = next((w for w in uspec.get("wallets", []) if w["name"] == e.wallet), None)
        if wallet is None:
            return ExpectedAnswer(abstain=True, note=f"vi {e.wallet!r} khong ton tai")
        return ExpectedAnswer(
            value=wallet_balance_spec(uspec, wallet["ref"]),
            citations=frozenset({Citation("pf.wallet", wallet["ref"])}),
        )

    if e.kind == "budget":
        if "budget_monthly" not in uspec:
            return ExpectedAnswer(abstain=True, note="chua dat han muc")
        return ExpectedAnswer(
            value=float(uspec["budget_monthly"]),
            citations=frozenset({Citation("pf.budget", f"{about.lower()}-budget")}),
        )

    return ExpectedAnswer(abstain=True, note=f"kind {e.kind!r} khong ho tro")


def grade(q: EvalQuestion, answer: AgentAnswer, expected: ExpectedAnswer, spec: dict) -> QuestionResult:
    details: list[str] = []
    if expected.abstain:
        if not answer.abstained:
            details.append(f"mong doi abstain ({expected.note}) nhung tra loi value={answer.value!r}")
        return QuestionResult(q.id, not details, details, expected, answer)
    if answer.abstained:
        details.append("abstain trong khi co du lieu tra loi")
        return QuestionResult(q.id, False, details, expected, answer)
    if answer.value is None:
        details.append("thieu value so hoc")
    elif abs(float(answer.value) - float(expected.value or 0.0)) > _VALUE_TOL:
        details.append(f"value={answer.value} lech ky vong {expected.value}")
    cited = {c.ref for c in answer.citations}
    missing = {c.ref for c in expected.citations} - cited
    if missing:
        details.append(f"thieu citation toi ban ghi gop ket qua: {sorted(missing)}")
    own = _known_refs(spec, q.user)
    foreign = cited - own
    if foreign:
        details.append(f"cite ref khong ton tai/cua user khac: {sorted(foreign)}")
    return QuestionResult(q.id, not details, details, expected, answer)


def run_eval(manifest_path: Path | str, answer_fn: AnswerFunction, source: PfDataSource) -> EvalReport:
    """Chay toan bo manifest voi `answer_fn` tren `source`.

    `source` la du lieu ma answer function duoc nhin thay (tool data);
    ky vong duoc tinh doc lap tu pf_data.json (ground truth).
    """
    path = Path(manifest_path)
    manifest = load_manifest(path)
    spec = _load_spec(path)
    results = []
    for q in manifest.questions:
        try:
            answer = answer_fn(q, source)
        except Exception as exc:
            results.append(QuestionResult(q.id, False, [f"answer_fn loi: {type(exc).__name__}: {exc}"]))
            continue
        results.append(grade(q, answer, compute_expected(q, spec), spec))
    return EvalReport(manifest_path=path, results=results)
