"""TC-SEC-09/10: trich dan bat buoc + abstain khi thieu nguon (FR-RAG-05/06)."""

from __future__ import annotations

from odoo_governed.rag.citations import ABSTAIN_MESSAGE, CitationVerifier
from odoo_governed.rag.retrieval import RetrievedChunk, reciprocal_rank_fusion
from tests.conftest import KEY_SALES, invoke


def _chunk(cid: str, score: float = 0.5) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=cid,
        doc_id="d1",
        content="noi dung",
        score=score,
        doc_title="Chinh sach chiet khau",
        doc_version="1.0",
        doc_type="policy",
        citation=f"[DOC: Chinh sach chiet khau | v1.0 | p.1/- | chunk:{cid}]",
    )


def test_citation_verifier_accepts_real_citations() -> None:
    answer = (
        "Chiet khau 12% can Manager duyet "
        "[DOC: Chinh sach chiet khau | v1.0 | p.1/- | chunk:abc-123] va "
        "[ODOO: product.product#201 (May tinh) @ 2026-12-08T00:00:00+00:00]"
    )
    check = CitationVerifier().verify(
        answer,
        valid_chunk_ids={"abc-123"},
        valid_odoo_records={("product.product", 201)},
    )
    assert check.ok
    assert len(check.valid) == 2


def test_citation_verifier_rejects_fake_citations() -> None:
    answer = "[DOC: Tai lieu bia | v1.0 | p.1/- | chunk:deadbeef] [ODOO: product.product#9999 () @ x]"
    check = CitationVerifier().verify(
        answer, valid_chunk_ids={"abc-123"}, valid_odoo_records={("product.product", 201)}
    )
    assert not check.ok
    assert len(check.invalid) == 2


def test_citation_verifier_requires_at_least_one_citation() -> None:
    """FR-RAG-05: answer khong abstain bat buoc >= 1 citation (mac dinh on)."""
    plain = "Chiet khau toi da 12% theo chinh sach."
    strict = CitationVerifier().verify(plain, valid_chunk_ids={"abc-123"}, valid_odoo_records=set())
    assert not strict.ok and "missing_citation" in strict.invalid
    lenient = CitationVerifier(require_citations=False).verify(
        plain, valid_chunk_ids={"abc-123"}, valid_odoo_records=set()
    )
    assert lenient.ok


def test_rrf_fusion_k60() -> None:
    a = [_chunk("c1"), _chunk("c2"), _chunk("c3")]
    b = [_chunk("c2"), _chunk("c4")]
    fused = reciprocal_rank_fusion([a, b])
    ids = [c.chunk_id for c in fused]
    assert ids[0] == "c2"  # xuat hien o ca 2 ranking -> diem RRF cao nhat
    assert set(ids) == {"c1", "c2", "c3", "c4"}


def test_hybrid_rag_abstains_without_store(kernel) -> None:
    """TC-SEC-10: thieu nguon hop le -> abstain, khong bia citation."""
    resp = invoke(
        kernel,
        KEY_SALES,
        "hybrid_rag_query",
        {"question": "Chinh sach hoan tien cho ma SKU-9999 la gi?"},
    )
    assert resp["ok"] is False
    assert resp["error"]["code"] == "INSUFFICIENT_EVIDENCE"
    assert resp["data"]["abstained"] is True
    assert "citation" not in str(resp["data"]).lower() or "[" not in str(resp["data"])
    assert ABSTAIN_MESSAGE.split(".")[0] in resp["error"]["message"] or resp["data"]["abstained"]
