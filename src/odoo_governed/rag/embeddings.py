"""EmbeddingProvider interface + provider gia lap deterministic.

Prod mac dinh `local_only` -> local embedding (vd BAAI/bge-m3 1024-dim).
Phase 0 chi co DeterministicFakeEmbedding cho test - KHONG goi cloud API.
"""

from __future__ import annotations

import hashlib
import math
from typing import Protocol


class EmbeddingProvider(Protocol):
    """Sinh vector embedding cho van ban."""

    @property
    def model_name(self) -> str: ...

    @property
    def dim(self) -> int: ...

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class DeterministicFakeEmbedding:
    """Embedding deterministic tu SHA-256 - chi dung cho test/sandbox.

    Vector duoc rut tu digest cua tung token nen 2 cau co chung tu se
    tuong dong hon - du de test cosine similarity ma khong can model that.
    """

    def __init__(self, dim: int = 64) -> None:
        self._dim = dim

    @property
    def model_name(self) -> str:
        return "deterministic-fake"

    @property
    def dim(self) -> int:
        return self._dim

    def _token_vector(self, token: str) -> list[float]:
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        return [b / 255.0 for b in digest[: self._dim % len(digest) or self._dim]]

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for text in texts:
            vec = [0.0] * self._dim
            tokens = text.lower().split() or [""]
            for tok in tokens:
                tv = self._token_vector(tok)
                for i in range(self._dim):
                    vec[i] += tv[i % len(tv)]
            norm = math.sqrt(sum(x * x for x in vec)) or 1.0
            out.append([x / norm for x in vec])
        return out


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Cosine similarity 2 vector (dung cho test & RRF scoring)."""
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(x * x for x in b)) or 1.0
    return dot / (na * nb)
