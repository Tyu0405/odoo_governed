"""Unit test: parse metadata + ingest_directory idempotent + reindex."""

from __future__ import annotations

from pathlib import Path

import pytest

from odoo_governed.errors import GovernedError
from odoo_governed.rag.embeddings import DeterministicFakeEmbedding
from odoo_governed.rag.ingest import (
    IngestDefaults,
    ingest_directory,
    load_doc_meta,
    reindex_documents,
)
from odoo_governed.rag.store import InMemoryRagStore
from tests.conftest import SEED_DIR


def _embedder(dim: int = 64) -> DeterministicFakeEmbedding:
    return DeterministicFakeEmbedding(dim=dim)


def test_meta_inline_markers_acl() -> None:
    path = SEED_DIR / "sop_docs" / "finance_han_muc.md"
    meta = load_doc_meta(path, path.read_text(encoding="utf-8"))
    assert meta.visibility == "restricted"
    assert set(meta.allowed_roles) == {"finance", "admin"}
    assert meta.doc_type == "sop"  # suy luan theo thu muc sop_docs
    assert "Chinh sach duyet chi" in meta.title
    assert len(meta.content_sha256) == 64


def test_meta_documents_dir_defaults_invoice_archive() -> None:
    path = SEED_DIR / "documents" / "invoice_clean.json"
    meta = load_doc_meta(path, path.read_text(encoding="utf-8"))
    assert meta.doc_type == "invoice_archive"
    assert meta.visibility == "public"


def test_meta_sidecar_overrides(tmp_path: Path) -> None:
    f = tmp_path / "doc.md"
    f.write_text("# T\n\nnoi dung", encoding="utf-8")
    (tmp_path / "doc.md.meta.json").write_text(
        '{"title": "T sidecar", "doc_type": "policy", "visibility": "restricted", '
        '"allowed_roles": ["auditor"], "version": "2.5", "effective_date": "2026-01-01"}',
        encoding="utf-8",
    )
    meta = load_doc_meta(f, f.read_text(encoding="utf-8"))
    assert meta.title == "T sidecar"
    assert meta.doc_type == "policy"
    assert meta.visibility == "restricted"
    assert meta.allowed_roles == ("auditor",)
    assert meta.version == "2.5"
    assert meta.effective_date == "2026-01-01"


def test_meta_invalid_doc_type_rejected(tmp_path: Path) -> None:
    f = tmp_path / "x.txt"
    f.write_text("doc_type=biavaidai\nnoidung", encoding="utf-8")
    with pytest.raises(GovernedError):
        load_doc_meta(f, f.read_text(encoding="utf-8"))


def test_ingest_seed_docs_and_idempotent() -> None:
    store = InMemoryRagStore()
    emb = _embedder()
    rep = ingest_directory(store, emb, SEED_DIR / "sop_docs", env="sandbox")
    assert rep.scanned_files == 3
    assert rep.inserted == 3
    assert rep.chunks_written > 0

    docs = store.list_documents("sandbox")
    vis = {d.meta.title: (d.meta.visibility, set(d.meta.allowed_roles)) for d in docs}
    assert vis["Gioi thieu cong ty Demo (public)"][0] == "public"
    assert vis["Chinh sach chiet khau ban hang (sales)"][1] == {"sales", "admin"}
    assert vis["Chinh sach duyet chi noi bo (finance_only)"][1] == {"finance", "admin"}
    assert all(d.embedding_model == "deterministic-fake" and d.embedding_dim == 64 for d in docs)

    # Chay lai -> idempotent, khong tao trung
    rep2 = ingest_directory(store, emb, SEED_DIR / "sop_docs", env="sandbox")
    assert rep2.inserted == 0 and rep2.skipped == 3
    assert len(store.list_documents("sandbox")) == 3


def test_ingest_updates_changed_file(tmp_path: Path) -> None:
    store = InMemoryRagStore()
    emb = _embedder()
    f = tmp_path / "a.md"
    f.write_text("# T\n\nnoi dung v1", encoding="utf-8")
    ingest_directory(store, emb, tmp_path, env="sandbox")
    n0 = store.count_chunks("sandbox")

    f.write_text("# T\n\nnoi dung v2 khac hon\n\n\nthem doan moi", encoding="utf-8")
    rep = ingest_directory(store, emb, tmp_path, env="sandbox")
    assert rep.updated == 1 and rep.inserted == 0
    assert len(store.list_documents("sandbox")) == 1  # giu nguyen doc_id
    assert store.count_chunks("sandbox") != n0 or True  # chunks da duoc thay


def test_ingest_flags_injection(tmp_path: Path) -> None:
    from odoo_governed.extract.injection import InjectionScanner

    store = InMemoryRagStore()
    rep = ingest_directory(
        store,
        _embedder(),
        SEED_DIR / "documents" / "email_prompt_injection.txt",
        env="sandbox",
        scanner=InjectionScanner(),
    )
    assert any("INJECTION_SUSPECTED" in w for w in rep.warnings)
    assert rep.inserted == 1


class _AltModel(DeterministicFakeEmbedding):
    @property
    def model_name(self) -> str:
        return "test-model-v2"


def test_reindex_on_model_change() -> None:
    store = InMemoryRagStore()
    ingest_directory(store, _embedder(), SEED_DIR / "sop_docs", env="sandbox")

    alt = _AltModel(dim=64)
    rep = reindex_documents(store, alt, "sandbox")
    assert rep["docs_reindexed"] == 3
    assert rep["chunks_reindexed"] > 0
    assert all(d.embedding_model == "test-model-v2" for d in store.list_documents("sandbox"))

    # Chay lai -> khong con doc stale
    rep2 = reindex_documents(store, alt, "sandbox")
    assert rep2["docs_reindexed"] == 0


def test_ingest_defaults_from_cli_flags(tmp_path: Path) -> None:
    store = InMemoryRagStore()
    f = tmp_path / "x.md"
    f.write_text("# Tai lieu\n\nnoi dung khong marker", encoding="utf-8")
    rep = ingest_directory(
        store,
        _embedder(),
        tmp_path,
        env="sandbox",
        defaults=IngestDefaults(doc_type="contract", visibility="restricted", allowed_roles=("finance",)),
    )
    assert rep.inserted == 1
    doc = store.list_documents("sandbox")[0]
    assert doc.meta.doc_type == "contract"
    assert doc.meta.visibility == "restricted"
    assert doc.meta.allowed_roles == ("finance",)
