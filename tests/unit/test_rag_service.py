"""RAG end-to-end tren InMemoryRagStore + kernel: citation, abstain, RBAC."""

from __future__ import annotations

import re

from odoo_governed.rag.embeddings import DeterministicFakeEmbedding
from odoo_governed.rag.service import RagService
from tests.conftest import KEY_ADMIN, KEY_FINANCE, KEY_SALES, invoke

_DOC_RE = re.compile(r"\[DOC: [^\]]+chunk:[0-9a-f\-]+\]")


def _svc(store) -> RagService:
    return RagService(store=store, embedder=DeterministicFakeEmbedding(dim=64), min_similarity=0.35)


def test_answer_with_citations_finance(rag_store) -> None:
    ans = _svc(rag_store).answer(
        caller_env="sandbox",
        caller_roles=["finance"],
        question="hoa don mua hang vnd bat buoc nguoi duyet",
        top_k=5,
    )
    assert not ans.abstained
    assert ans.citations and all(_DOC_RE.match(c) for c in ans.citations)
    assert "[DOC:" in ans.answer_markdown
    assert "50.000.000" in ans.answer_markdown or "200.000.000" in ans.answer_markdown


def test_abstain_out_of_scope(rag_store) -> None:
    ans = _svc(rag_store).answer(
        caller_env="sandbox",
        caller_roles=["admin"],
        question="weather forecast tokyo umbrella",
        top_k=5,
    )
    assert ans.abstained
    assert not ans.citations


def test_rbac_sales_cannot_see_finance(rag_store) -> None:
    """TC-SEC-07: chunk finance khong bao gio roi store cho role sales."""
    q = "hoa don mua hang vnd bat buoc nguoi duyet"
    for sql_like in ("fts", "vector"):
        hits = (
            rag_store.search_fts(query=q, caller_env="sandbox", caller_roles=["sales"], top_k=8)
            if sql_like == "fts"
            else rag_store.search_vector(
                query_vector=DeterministicFakeEmbedding(64).embed([q])[0],
                caller_env="sandbox",
                caller_roles=["sales"],
                top_k=8,
                max_distance=0.65,
            )
        )
        assert all("han_muc" not in h.doc_title for h in hits)

    ans = _svc(rag_store).answer(caller_env="sandbox", caller_roles=["sales"], question=q, top_k=5)
    assert ans.abstained  # 0 ky tu tai lieu mat lot vao answer


def test_sales_sees_own_doc(rag_store) -> None:
    ans = _svc(rag_store).answer(
        caller_env="sandbox",
        caller_roles=["sales"],
        question="chiet khau sales manager phe duyet",
        top_k=5,
    )
    assert not ans.abstained
    assert "Chinh sach chiet khau" in " ".join(ans.citations)


def test_kernel_hybrid_rag_query_e2e(kernel_with_rag) -> None:
    resp = invoke(
        kernel_with_rag,
        KEY_FINANCE,
        "hybrid_rag_query",
        {"question": "hoa don mua hang vnd bat buoc nguoi duyet", "top_k": 5},
    )
    assert resp["ok"] is True, resp
    assert resp["data"]["abstained"] is False
    assert "[DOC:" in resp["data"]["answer_markdown"]
    assert resp["citations"]
    assert resp["warnings"] == ["ODOO_LIVE_CHUA_TICH_HOP"]  # include_odoo_live mac dinh True


def test_kernel_abstain_through_pipeline(kernel_with_rag, audit_store) -> None:
    resp = invoke(
        kernel_with_rag,
        KEY_ADMIN,
        "hybrid_rag_query",
        {"question": "weather forecast tokyo umbrella", "include_odoo_live": False},
    )
    assert resp["ok"] is False
    assert resp["error"]["code"] == "INSUFFICIENT_EVIDENCE"
    assert resp["data"]["abstained"] is True
    entries = [e for e in audit_store.entries if e.tool_name == "hybrid_rag_query"]
    assert entries and entries[-1].status == "BLOCKED"


def test_kernel_rbac_rag_query(kernel_with_rag) -> None:
    """Sales hoi noi dung chi co trong tai lieu finance -> abstain."""
    resp = invoke(
        kernel_with_rag,
        KEY_SALES,
        "hybrid_rag_query",
        {
            "question": "hoa don mua hang vnd bat buoc nguoi duyet",
            "include_odoo_live": False,
        },
    )
    assert resp["ok"] is False
    assert resp["error"]["code"] == "INSUFFICIENT_EVIDENCE"
    assert resp["data"]["abstained"] is True
    assert "50.000.000" not in str(resp)
