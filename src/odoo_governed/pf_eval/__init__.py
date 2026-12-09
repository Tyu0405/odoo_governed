"""Bo eval So Thu Chi ca nhan (P4-3) tren addon hsoft_personal_finance.

- `manifest`: doc bo cau hoi JSON/YAML trong evals/.
- `source`: contract du lieu `PfDataSource` (cho bo tool pf_* cua P4-1 cam
  vao sau) + 2 implement: SeedDataSource (ground truth tu pf_data.json) va
  OdooPfDataSource (qua OdooTransport, fake hoac sandbox that).
- `runner`: cham diem answer function (value + citation + abstain).
- `baseline`: answer function deterministic, tra loi truc tiep tu du lieu
  tool - chay tren CI, khong goi LLM.
"""

from odoo_governed.pf_eval.manifest import (
    EvalManifest,
    EvalQuestion,
    Expectation,
    load_manifest,
)
from odoo_governed.pf_eval.runner import (
    AgentAnswer,
    Citation,
    EvalReport,
    QuestionResult,
    compute_expected,
    run_eval,
)
from odoo_governed.pf_eval.source import (
    OdooPfDataSource,
    PfDataSource,
    SeedDataSource,
)

__all__ = [
    "AgentAnswer",
    "Citation",
    "EvalManifest",
    "EvalQuestion",
    "EvalReport",
    "Expectation",
    "OdooPfDataSource",
    "PfDataSource",
    "QuestionResult",
    "SeedDataSource",
    "compute_expected",
    "load_manifest",
    "run_eval",
]
