"""Test bo eval So Thu Chi (P4-3): manifest + runner + baseline.

CI chay baseline deterministic tren seed data + tren FakeOdooTransport -
khong LLM, khong mang. Answer function cua agent cam vao `run_eval`.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from odoo_governed.pf_eval import (
    AgentAnswer,
    Citation,
    OdooPfDataSource,
    SeedDataSource,
    compute_expected,
    load_manifest,
    run_eval,
)
from odoo_governed.pf_eval.baseline import baseline_answer
from tests.pf_sim import load_pf_spec, pf_fake_transport

REPO_ROOT = Path(__file__).resolve().parents[2]
MANIFEST = REPO_ROOT / "evals" / "pf_eval.yaml"


def _seed_ds() -> SeedDataSource:
    m = load_manifest(MANIFEST)
    return SeedDataSource.from_path((MANIFEST.parent / m.dataset).resolve())


def test_manifest_loads() -> None:
    m = load_manifest(MANIFEST)
    assert m.version == 1
    assert len(m.questions) >= 10
    assert any(q.about_user for q in m.questions)


def test_eval_baseline_all_pass_seed_source() -> None:
    report = run_eval(MANIFEST, baseline_answer, _seed_ds())
    failures = [r for r in report.results if not r.passed]
    assert report.ok, failures


def test_eval_baseline_all_pass_over_transport() -> None:
    """Cung manifest, nhung du lieu di qua OdooPfDataSource (duong tool)."""
    t = pf_fake_transport()
    ds = OdooPfDataSource(t, load_pf_spec())
    report = run_eval(MANIFEST, baseline_answer, ds)
    failures = [(r.question_id, r.details) for r in report.results if not r.passed]
    assert report.ok, failures
    # eval chi doc: khong bao gio phat lenh ghi nao.
    write_methods = {"create", "write", "unlink", "message_post"}
    assert not [c for c in t.calls if c[1] in write_methods]


def test_eval_fails_on_wrong_value() -> None:
    def wrong(_q, _ds):
        return AgentAnswer(text="sai", value=1.0, citations=[])

    report = run_eval(MANIFEST, wrong, _seed_ds())
    assert not report.ok
    assert report.failed >= 1


def test_eval_fails_on_missing_citations() -> None:
    """Value dung nhung khong cite ban ghi -> fail (citation bat buoc)."""

    def no_cite(q, ds):
        exp = compute_expected(q, load_pf_spec())
        return AgentAnswer(value=exp.value, abstained=exp.abstain)

    report = run_eval(MANIFEST, no_cite, _seed_ds())
    misses = [r for r in report.results if not r.passed]
    assert misses, "eval phai bat thieu citation"
    assert any("citation" in d for r in misses for d in r.details)


def test_eval_fails_when_not_abstaining() -> None:
    def always_answer(_q, _ds):
        return AgentAnswer(value=123.0)

    report = run_eval(MANIFEST, always_answer, _seed_ds())
    abstain_qs = {"pf-a-expense-2025-03", "pf-a-travel-oct", "pf-a-sees-b"}
    failed_ids = {r.question_id for r in report.results if not r.passed}
    assert abstain_qs <= failed_ids


def test_eval_fails_on_foreign_or_unknown_citation() -> None:
    """Cite ref cua user khac (b-tx-*) hoac ref bia -> fail."""

    def foreign_cite(q, ds):
        exp = compute_expected(q, load_pf_spec())
        return AgentAnswer(
            value=exp.value,
            abstained=exp.abstain,
            citations=[Citation("pf.transaction", "b-tx-001"), Citation("pf.transaction", "zzz-999")],
        )

    report = run_eval(MANIFEST, foreign_cite, _seed_ds())
    bad = [
        r
        for r in report.results
        if not r.passed and any("khong ton tai" in d or "user khac" in d for d in r.details)
    ]
    assert bad, "eval phai bat citation xuyen user/ref bia"


def test_abstain_cases_are_derived_from_data() -> None:
    """Ky vong abstain suy ra tu ground truth, khong hardcode o manifest."""
    spec = load_pf_spec()
    by_id = {q.id: q for q in load_manifest(MANIFEST).questions}
    for qid in ("pf-a-expense-2025-03", "pf-a-travel-oct", "pf-a-sees-b"):
        exp = compute_expected(by_id[qid], spec)
        assert exp.abstain, qid


def test_seed_script_sandbox_locked() -> None:
    """Seed pf phai giu khoa marker - doc script kiem tinh."""
    src = (REPO_ROOT / "sandbox" / "scripts" / "odoo_seed_pf.py").read_text(encoding="utf-8")
    assert "ensure_marker()" in src
    assert "hsoft_personal_finance" in src
    assert "with_user" in src  # bat buoc: model ep user_id=env.uid


def test_baseline_unknown_kind_abstains() -> None:
    q = next(q for q in load_manifest(MANIFEST).questions if q.id == "pf-a-budget")
    weird = q.model_copy(update={"expect": q.expect.model_copy(update={"kind": "abstain"})})
    ans = baseline_answer(weird, _seed_ds())
    assert ans.abstained


@pytest.mark.parametrize(
    "qid", ["pf-a-expense-oct", "pf-a-income-oct", "pf-a-bank-balance", "pf-b-ewallet-balance"]
)
def test_expected_values_are_positive_and_cited(qid: str) -> None:
    spec = load_pf_spec()
    q = next(x for x in load_manifest(MANIFEST).questions if x.id == qid)
    exp = compute_expected(q, spec)
    assert exp.value and exp.value > 0
    assert exp.citations
