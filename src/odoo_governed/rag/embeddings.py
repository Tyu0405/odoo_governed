"""EmbeddingProvider interface + cac provider (FR-RAG, SRS D1).

- `deterministic-fake` (mac dinh): embedding gia deterministic tu SHA-256,
  nhe, khong can model that - dung cho CI/may yeu.
- `bge-m3`: BAAI/bge-m3 1024-dim local qua ONNX Runtime (prod mac dinh
  theo SRS D1). Can optional deps `onnxruntime`/`tokenizers`/`huggingface-hub`
  (`uv sync --extra local-embed`).
- `cloud:<vendor>:<model>`: placeholder cho Phase 2 - bat buoc di qua
  EgressFilter; `DATA_EGRESS_POLICY=local_only` se chan (EgressBlocked).
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import TYPE_CHECKING, Any, Protocol

from odoo_governed.errors import ErrorCode, GovernedError

if TYPE_CHECKING:
    from odoo_governed.egress.filter import EgressFilter


class EmbeddingProvider(Protocol):
    """Sinh vector embedding cho van ban."""

    @property
    def model_name(self) -> str: ...

    @property
    def dim(self) -> int: ...

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class DeterministicFakeEmbedding:
    """Embedding deterministic tu SHA-256 - chi dung cho test/sandbox/CI.

    Bag-of-words random projection: moi unique token anh xa sang mot
    vector ±1 doc lap tren toan dim (hash token + block index), duoc
    chuan hoa don vi truoc khi cong. Cosine giua 2 text ~ so token chung
    / sqrt(m*n) - du de test retrieval ma khong can model that.
    """

    _TOKEN_RE = re.compile(r"\w+", re.UNICODE)

    def __init__(self, dim: int = 64) -> None:
        self._dim = dim

    @property
    def model_name(self) -> str:
        return "deterministic-fake"

    @property
    def dim(self) -> int:
        return self._dim

    def _token_vector(self, token: str) -> list[float]:
        # Toan dim doc lap: hash "{token}:{block}" cho tung 32-byte block.
        raw: list[float] = []
        block = 0
        while len(raw) < self._dim:
            digest = hashlib.sha256(f"{token}:{block}".encode()).digest()
            raw.extend((b - 127.5) / 127.5 for b in digest)
            block += 1
        tv = raw[: self._dim]
        norm = math.sqrt(sum(x * x for x in tv)) or 1.0
        return [x / norm for x in tv]

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for text in texts:
            vec = [0.0] * self._dim
            tokens = set(self._TOKEN_RE.findall(text.lower())) or {""}
            for tok in tokens:
                tv = self._token_vector(tok)
                for i in range(self._dim):
                    vec[i] += tv[i]
            norm = math.sqrt(sum(x * x for x in vec)) or 1.0
            out.append([x / norm for x in vec])
        return out


class BgeM3OnnxEmbedding:
    """Embedding local `BAAI/bge-m3` (1024-dim) qua ONNX Runtime (SRS D1).

    Tai truc tiep `onnx/model.onnx` (+ external data) va `tokenizer.json`
    tu HF repo `BAAI/bge-m3` qua `huggingface_hub` (cache local). Tat ca
    tinh toan chay trong process - 0% du lieu di ra ngoai sau khi model
    da duoc cache. Import luoi bieng: thieu dependency -> loi ro rang,
    goi y cai `uv sync --extra local-embed`.
    """

    MODEL_NAME = "BAAI/bge-m3"
    DIM = 1024
    _REPO = "BAAI/bge-m3"
    _MODEL_FILES = ("onnx/model.onnx", "onnx/model.onnx_data")
    _TOKENIZER_FILE = "tokenizer.json"
    _MAX_LEN = 1024

    def __init__(self, *, cache_dir: str | None = None) -> None:
        try:
            import numpy as np
            import onnxruntime as ort
            from huggingface_hub import hf_hub_download
            from tokenizers import Tokenizer
        except ImportError as exc:
            raise GovernedError(
                ErrorCode.VALIDATION_ERROR,
                "EMBEDDING_MODEL=bge-m3 can onnxruntime+tokenizers+huggingface-hub "
                "- cai bang `uv sync --extra local-embed`",
            ) from exc
        self._np = np
        tok_path = hf_hub_download(repo_id=self._REPO, filename=self._TOKENIZER_FILE, cache_dir=cache_dir)
        model_paths = [
            hf_hub_download(repo_id=self._REPO, filename=f, cache_dir=cache_dir) for f in self._MODEL_FILES
        ]
        self._tok = Tokenizer.from_file(tok_path)
        self._tok.enable_truncation(max_length=self._MAX_LEN)
        self._tok.enable_padding()
        self._sess = ort.InferenceSession(model_paths[0], providers=["CPUExecutionProvider"])
        self._input_names = {i.name for i in self._sess.get_inputs()}

    @property
    def model_name(self) -> str:
        return self.MODEL_NAME

    @property
    def dim(self) -> int:
        return self.DIM

    def embed(self, texts: list[str]) -> list[list[float]]:
        np = self._np
        encs = self._tok.encode_batch(list(texts))
        feeds: dict[str, Any] = {}
        if "input_ids" in self._input_names:
            feeds["input_ids"] = np.array([e.ids for e in encs], dtype=np.int64)
        if "attention_mask" in self._input_names:
            feeds["attention_mask"] = np.array([e.attention_mask for e in encs], dtype=np.int64)
        if "token_type_ids" in self._input_names:
            feeds["token_type_ids"] = np.array([e.type_ids for e in encs], dtype=np.int64)
        # Output dau tien = last_hidden_state; dense embedding = CLS pooling
        # + L2 normalize (giong FlagEmbedding.normalize_embeddings=True).
        hidden = self._sess.run(None, feeds)[0]
        vecs = hidden[:, 0, :]
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        vecs = vecs / norms
        return [[float(x) for x in row] for row in vecs]


# Endpoint cloud embedding (placeholder Phase 2 - van qua EgressFilter)
_CLOUD_ENDPOINTS: dict[str, str] = {
    "openai": "https://api.openai.com/v1/embeddings",
    "gemini": "https://generativelanguage.googleapis.com",
    "cohere": "https://api.cohere.com",
    "mistral": "https://api.mistral.ai",
}


def build_embedding_provider(
    spec: str,
    *,
    dim: int,
    egress: EgressFilter,
    cache_dir: str = "",
) -> EmbeddingProvider:
    """Chon provider theo `EMBEDDING_MODEL`.

    - `deterministic-fake` | `fake`: fake deterministic cho CI/may yeu.
    - `bge-m3` | `BAAI/bge-m3` | `local:bge-m3`: local ONNX bge-m3.
    - `cloud:<vendor>:<model>`: PHASE 2 - kiem tra egress truoc;
      `local_only` -> EgressBlocked; `cloud_zdr` -> chua trien khai.
    """
    low = (spec or "deterministic-fake").strip().lower()
    if low in ("deterministic-fake", "fake"):
        return DeterministicFakeEmbedding(dim=dim)
    if low in ("bge-m3", "baai/bge-m3", "local:bge-m3"):
        return BgeM3OnnxEmbedding(cache_dir=cache_dir or None)
    if low.startswith("cloud:"):
        parts = low.split(":")
        vendor = parts[1] if len(parts) > 1 else ""
        endpoint = _CLOUD_ENDPOINTS.get(vendor)
        if endpoint is None:
            raise GovernedError(
                ErrorCode.VALIDATION_ERROR,
                f"Embedding cloud vendor '{vendor}' khong ho tro (co: {', '.join(sorted(_CLOUD_ENDPOINTS))})",
            )
        # Chan cloud provider khi DATA_EGRESS_POLICY=local_only (TC-SEC-11).
        egress.assert_allowed(endpoint, provider=spec)
        raise GovernedError(
            ErrorCode.VALIDATION_ERROR,
            f"Provider embedding cloud '{spec}' chua trien khai (Phase 2)",
        )
    raise GovernedError(
        ErrorCode.VALIDATION_ERROR,
        f"EMBEDDING_MODEL '{spec}' khong ho tro (chon: deterministic-fake | bge-m3 | cloud:<vendor>:<model>)",
    )


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Cosine similarity 2 vector (dung cho test & RRF scoring)."""
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(x * x for x in b)) or 1.0
    return dot / (na * nb)
