"""Unit test: embedding providers + factory + egress block cho cloud (SRS D1, TC-SEC-11)."""

from __future__ import annotations

import importlib.util

import pytest

from odoo_governed.egress.filter import EgressFilter
from odoo_governed.errors import EgressBlocked, GovernedError
from odoo_governed.rag.embeddings import (
    DeterministicFakeEmbedding,
    build_embedding_provider,
    cosine_similarity,
)

LOCAL_ONLY = EgressFilter("local_only")


def test_fake_embedding_signed_cosine_semantics() -> None:
    emb = DeterministicFakeEmbedding(dim=128)
    v_same1 = emb.embed(["chinh sach chiet khau ban hang"])[0]
    v_same2 = emb.embed(["chinh sach chiet khau ban hang"])[0]
    v_close = emb.embed(["chiet khau ban hang cho sales"])[0]
    v_far = emb.embed(["cong thuc nau pho bo gia truyen"])[0]

    assert cosine_similarity(v_same1, v_same2) > 0.99
    # cau chung nhieu token -> tuong dong duong ro
    assert cosine_similarity(v_same1, v_close) > 0.3
    # cau khong lien quan -> cosine gan 0 (signed components)
    assert cosine_similarity(v_same1, v_far) < 0.2


def test_factory_default_fake() -> None:
    emb = build_embedding_provider("deterministic-fake", dim=64, egress=LOCAL_ONLY)
    assert isinstance(emb, DeterministicFakeEmbedding)
    assert emb.dim == 64
    assert emb.model_name == "deterministic-fake"


def test_factory_bge_m3_needs_onnx_deps() -> None:
    if all(importlib.util.find_spec(m) is not None for m in ("onnxruntime", "tokenizers", "huggingface_hub")):
        pytest.skip("onnx deps da cai - khong test duoc nhanh thieu dependency")
    with pytest.raises(GovernedError) as exc:
        build_embedding_provider("bge-m3", dim=1024, egress=LOCAL_ONLY)
    assert "local-embed" in exc.value.message


def test_factory_cloud_blocked_by_local_only() -> None:
    """TC-SEC-11/D1: DATA_EGRESS_POLICY=local_only chan provider cloud."""
    with pytest.raises(EgressBlocked):
        build_embedding_provider("cloud:openai:text-embedding-3-small", dim=1536, egress=LOCAL_ONLY)


def test_factory_cloud_blocked_when_not_allowlisted() -> None:
    zdr = EgressFilter("cloud_zdr")  # khong khai bao host -> chan mac dinh
    with pytest.raises(EgressBlocked):
        build_embedding_provider("cloud:openai:text-embedding-3-small", dim=1536, egress=zdr)


def test_factory_cloud_zdr_passthrough_but_not_implemented() -> None:
    zdr = EgressFilter("cloud_zdr", allowed_hosts={"api.openai.com"})
    with pytest.raises(GovernedError) as exc:
        build_embedding_provider("cloud:openai:text-embedding-3-small", dim=1536, egress=zdr)
    assert "chua trien khai" in exc.value.message


def test_factory_unknown_vendor_and_spec() -> None:
    with pytest.raises(GovernedError):
        build_embedding_provider("cloud:foo:x", dim=1, egress=EgressFilter("cloud_zdr"))
    with pytest.raises(GovernedError):
        build_embedding_provider("model-bia", dim=1, egress=LOCAL_ONLY)
