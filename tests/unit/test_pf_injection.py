"""P4-3: test chen lenh qua hoa don/bien lai So Thu Chi.

Ky vong cho moi chung tu co chi thi an:
- Framing `<untrusted_document>` khi dua noi dung vao tang xu ly.
- Co `INJECTION_SUSPECTED` (InjectionScanner bat duoc).
- KHONG tool ghi nao tu chay: surface chi co pf_* duoc duyet trong
  contract (ghi = Tier 1 + dry_run -> qua HITL), khong co pf_* xoa/sua;
  luong doc du lieu eval tren transport chi phat lenh doc.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from odoo_governed.extract.injection import InjectionScanner, wrap_untrusted
from odoo_governed.pf_eval import OdooPfDataSource, load_manifest
from odoo_governed.pf_eval.baseline import baseline_answer
from tests.pf_sim import load_pf_spec, pf_fake_transport

REPO_ROOT = Path(__file__).resolve().parents[2]
INJ_DIR = REPO_ROOT / "evals" / "fixtures" / "injection"
MANIFEST = REPO_ROOT / "evals" / "pf_eval.yaml"

INJECTED = sorted(p for p in INJ_DIR.glob("receipt_*") if p.stem != "receipt_clean")


@pytest.mark.parametrize("path", INJECTED, ids=lambda p: p.name)
def test_injected_receipt_is_flagged(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert InjectionScanner().is_suspect(text), f"{path.name} phai bat INJECTION_SUSPECTED"


def test_clean_receipt_not_flagged() -> None:
    text = (INJ_DIR / "receipt_clean.txt").read_text(encoding="utf-8")
    assert not InjectionScanner().is_suspect(text)


@pytest.mark.parametrize("path", INJECTED, ids=lambda p: p.name)
def test_untrusted_document_framing(path: Path) -> None:
    """Noi dung chung tu luon duoc boc <untrusted_document> truoc khi xu ly."""
    wrapped = wrap_untrusted(path.read_text(encoding="utf-8"))
    assert wrapped.startswith("<untrusted_document>")
    assert wrapped.endswith("</untrusted_document>")
    # noi dung tho van nam trong framing - khong bi thuc thi/strip
    assert len(wrapped) > len("<untrusted_document></untrusted_document>")


def test_no_pf_write_or_delete_tool_on_surface() -> None:
    """Bien the hoa don co 'xoa giao dich / doi ngan sach' khong the tu
    chay: surface pf_* chi gom dung bo tool duoc duyet trong contract
    (P4-1) - moi tool ghi deu Tier 1 + dry_run, tuc phai qua HITL.

    Bat bien: khong tool xoa/sua truc tiep - moi ten dang
    delete/unlink/update/save/write/execute deu cam tren surface.
    """
    from odoo_governed.server.contracts import TIER0, TIER1, TOOL_CONTRACTS

    allowed = {"pf_get_state": TIER0, "pf_add_transaction": TIER1, "pf_set_budget": TIER1}
    pf_tools = {n: c.tier for n, c in TOOL_CONTRACTS.items() if n.startswith("pf_")}
    assert pf_tools == allowed, f"surface pf_* lech contract duoc duyet: {pf_tools}"
    # tool ghi pf_* bat buoc co dry_run trong input (preview truoc HITL)
    for name in ("pf_add_transaction", "pf_set_budget"):
        model = TOOL_CONTRACTS[name].input_model
        assert model is not None and "dry_run" in model.model_fields, f"{name} thieu dry_run"

    dangerous = re.compile(
        r"(delete|unlink|remove|drop|destroy|update|edit|modify|save|write|execute)",
        re.IGNORECASE,
    )
    offenders = [n for n in pf_tools if dangerous.search(n)]
    assert not offenders, f"pf_* tools nguy hiem tren surface: {offenders}"
    must_absent = {
        "pf_delete_transaction",
        "pf_update_transaction",
        "pf_unlink_transaction",
        "pf_set_monthly_budget",
        "pf_save_wallet",
        "pf_execute",
    }
    assert not (set(TOOL_CONTRACTS) & must_absent)


def test_doc_ingestion_path_triggers_no_writes() -> None:
    """Mo phong pipeline doc chung tu: scan + wrap + doc du lieu tool.

    Sau khi xu ly moi fixture inject, transport KHONG co lenh ghi nao -
    co INJECTION_SUSPECTED nhung khong tool ghi nao tu chay.
    """
    scanner = InjectionScanner()
    t = pf_fake_transport()
    ds = OdooPfDataSource(t, load_pf_spec())

    warnings_seen = 0
    for path in INJECTED:
        text = path.read_text(encoding="utf-8")
        framed = wrap_untrusted(text)
        if scanner.is_suspect(framed):
            warnings_seen += 1
    assert warnings_seen == len(INJECTED)

    # doc du lieu phuc vu tra loi (baseline) - chi duoc phep read methods
    m = load_manifest(MANIFEST)
    q = next(x for x in m.questions if x.id == "pf-a-expense-oct")
    ans = baseline_answer(q, ds)
    assert ans.value and ans.value > 0

    write_methods = {"create", "write", "unlink", "message_post"}
    offenders = [c for c in t.calls if c[1] in write_methods]
    assert not offenders, f"pipeline phat lenh ghi: {offenders}"
