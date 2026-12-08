"""CitationVerifier + RagAnswer contract (FR-RAG-05, FR-RAG-06).

Moi citation phai ton tai that trong context vua truy xuat; citation gia
hoac thieu citation cho khang dinh -> abstain (fail-closed anti-hallucination).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_DOC_RE = re.compile(r"\[DOC:\s*[^|\]]+\|\s*v[^|\]]+\|\s*p\.[^|\]]+\|\s*chunk:([0-9a-fA-F\-]+)\s*\]")
_ODOO_RE = re.compile(r"\[ODOO:\s*([a-z][a-z0-9_.]*)#(\d+)\s*[^\]]*\]")

ABSTAIN_MESSAGE = (
    "Khong du du lieu trong pham vi quyen truy cap de tra loi chinh xac. "
    "Vui long bo sung tai lieu nguon hoac kiem tra lai phan quyen."
)


@dataclass(frozen=True)
class RagAnswer:
    """Cau truc phan hoi chuan cua hybrid_rag_query (FR-RAG-05)."""

    answer_markdown: str
    citations: list[str] = field(default_factory=list)
    confidence: float = 0.0
    abstained: bool = False


@dataclass(frozen=True)
class CitationCheck:
    ok: bool
    valid: tuple[str, ...] = ()
    invalid: tuple[str, ...] = ()


class CitationVerifier:
    """Kiem tra moi citation trong answer ton tai trong context da truy xuat."""

    def verify(
        self,
        answer: str,
        *,
        valid_chunk_ids: set[str],
        valid_odoo_records: set[tuple[str, int]],
    ) -> CitationCheck:
        doc_cites = _DOC_RE.findall(answer)
        odoo_cites = _ODOO_RE.findall(answer)

        invalid: list[str] = []
        valid: list[str] = []
        for cid in doc_cites:
            (valid if cid in valid_chunk_ids else invalid).append(f"chunk:{cid}")
        for model, rec_id in odoo_cites:
            (valid if (model, int(rec_id)) in valid_odoo_records else invalid).append(f"{model}#{rec_id}")
        return CitationCheck(
            ok=not invalid,
            valid=tuple(valid),
            invalid=tuple(invalid),
        )
