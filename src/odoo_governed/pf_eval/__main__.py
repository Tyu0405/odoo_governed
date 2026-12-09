"""Chay eval local: `python -m odoo_governed.pf_eval evals/pf_eval.yaml`.

Mac dinh chay baseline deterministic tren seed data (khong can Odoo/LLM).
Answer function cua agent cam vao `run_eval` trong code, khong qua CLI nay.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from odoo_governed.pf_eval.baseline import baseline_answer
from odoo_governed.pf_eval.manifest import load_manifest
from odoo_governed.pf_eval.runner import run_eval
from odoo_governed.pf_eval.source import SeedDataSource


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="odoo-gov-eval")
    ap.add_argument("manifest", help="duong dan manifest eval (yaml/json)")
    ap.add_argument("--verbose", "-v", action="store_true", help="in chi tiet tung cau")
    args = ap.parse_args(argv)

    path = Path(args.manifest)
    manifest = load_manifest(path)
    ds = SeedDataSource.from_path((path.parent / manifest.dataset).resolve())
    report = run_eval(path, baseline_answer, ds)

    for r in report.results:
        mark = "PASS" if r.passed else "FAIL"
        print(f"[{mark}] {r.question_id}")
        if args.verbose or not r.passed:
            exp = r.expected
            exp_desc = "abstain" if exp.abstain else f"value={exp.value}"
            print(f"      expected: {exp_desc} citations={sorted(c.ref for c in exp.citations)}")
            print(f"      answer:   abstain={r.answer.abstained} value={r.answer.value}")
            for d in r.details:
                print(f"      - {d}")
    print(json.dumps({"passed": report.passed, "failed": report.failed, "total": len(report.results)}))
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
