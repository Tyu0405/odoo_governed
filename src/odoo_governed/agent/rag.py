"""RAG theo user cho giao dich pf.transaction (P4-2).

Bang `pf_tx_embeddings` co cot `user_id` (= scoped key_id cua user); MQI
truy van deu pre-filter `user_id = :caller_uid` va `env = :env` o TANG STORE
- user A khong bao gio doc duoc embedding cua user B.

Du lieu nap bang chinh key cua user: sau moi lan pf_get_state thanh cong,
transaction list duoc embed + upsert idempotent theo (env, user_id, tx_id).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from odoo_governed.rag.embeddings import EmbeddingProvider, cosine_similarity
from odoo_governed.rag.odoo_live import odoo_citation

DEFAULT_MAX_DISTANCE = 0.6
_TOP_K_MAX = 20


@dataclass(frozen=True)
class PfTxHit:
    """Mot giao dich tim duoc trong lich su cua user."""

    tx_id: int
    content: str
    score: float
    citations: tuple[str, ...]
    metadata: dict[str, Any] = field(default_factory=dict)


class PfTxEmbeddingStore(Protocol):
    """Store embedding giao dich theo user (PG pgvector hoac in-memory).

    `user_id` = scoped key_id (api_keys.key_id). Moi ham deu nhan env +
    user_id - pre-filter bat buoc o tang store, khong tin phia goi.
    """

    def upsert_tx(
        self,
        *,
        env: str,
        user_id: str,
        tx_id: int,
        tx_date: str,
        content: str,
        embedding: list[float],
        metadata: dict[str, Any],
    ) -> None: ...

    def search(
        self,
        *,
        env: str,
        user_id: str,
        query_vector: list[float],
        top_k: int,
        max_distance: float,
    ) -> list[PfTxHit]: ...

    def count(self, *, env: str, user_id: str) -> int: ...


@dataclass
class _MemTxRow:
    tx_id: int
    tx_date: str
    content: str
    embedding: list[float]
    metadata: dict[str, Any]


class InMemoryPfTxEmbeddingStore:
    """PfTxEmbeddingStore in-memory cho test - giu semantics user+env filter."""

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str, int], _MemTxRow] = {}

    def upsert_tx(
        self,
        *,
        env: str,
        user_id: str,
        tx_id: int,
        tx_date: str,
        content: str,
        embedding: list[float],
        metadata: dict[str, Any],
    ) -> None:
        self._rows[(env, user_id, tx_id)] = _MemTxRow(
            tx_id=tx_id,
            tx_date=tx_date,
            content=content,
            embedding=list(embedding),
            metadata=dict(metadata),
        )

    def search(
        self,
        *,
        env: str,
        user_id: str,
        query_vector: list[float],
        top_k: int,
        max_distance: float,
    ) -> list[PfTxHit]:
        scored: list[tuple[float, _MemTxRow]] = []
        for (r_env, r_uid, _tx), row in self._rows.items():
            if r_env != env or r_uid != user_id:
                continue
            sim = cosine_similarity(query_vector, row.embedding)
            if 1.0 - sim <= max_distance:
                scored.append((sim, row))
        scored.sort(key=lambda t: t[0], reverse=True)
        return [
            PfTxHit(
                tx_id=row.tx_id,
                content=row.content,
                score=sim,
                citations=(odoo_citation("pf.transaction", row.tx_id, str(row.metadata.get("note") or "")),),
                metadata=dict(row.metadata),
            )
            for sim, row in scored[:top_k]
        ]

    def count(self, *, env: str, user_id: str) -> int:
        return sum(1 for (e, u, _t) in self._rows if e == env and u == user_id)


def _m2o_name(v: Any) -> str:
    if isinstance(v, (list, tuple)) and len(v) > 1:
        return str(v[1])
    return str(v) if v else ""


def _m2o_id(v: Any) -> int | None:
    if isinstance(v, (list, tuple)) and v:
        return int(v[0])
    if v:
        return int(v)
    return None


def tx_content(tx: dict[str, Any]) -> str:
    """Text an dinh de embed 1 giao dich (note + loai + danh muc + vi)."""
    parts = [
        str(tx.get("tx_date") or ""),
        str(tx.get("tx_type") or ""),
        _m2o_name(tx.get("category_id")),
        _m2o_name(tx.get("wallet_id")),
        str(tx.get("note") or ""),
    ]
    text = " ".join(p for p in parts if p).strip()
    return re.sub(r"\s+", " ", text) or f"tx#{tx.get('id')}"


class PfTxRag:
    """RAG lich su giao dich cua MOT user (bind env + scoped_key_id).

    Tao moi moi luot chat - user_id khong bao gio den tu tham so tool nen
    khong the bi prompt-injection doi sang user khac.
    """

    def __init__(
        self,
        *,
        env: str,
        user_id: str,
        embedder: EmbeddingProvider,
        store: PfTxEmbeddingStore,
        max_distance: float = DEFAULT_MAX_DISTANCE,
    ) -> None:
        self._env = env
        self._user_id = user_id
        self._embedder = embedder
        self._store = store
        self._max_distance = max_distance

    @property
    def user_id(self) -> str:
        return self._user_id

    def index_state(self, state: dict[str, Any]) -> int:
        """Embed + upsert cac giao dich trong ket qua pf_get_state.

        Best-effort: loi embedding khong lam hong tool call (RAG la phu).
        Tra so transaction da index.
        """
        txs = list(state.get("transactions") or [])
        if not txs:
            return 0
        contents = [tx_content(t) for t in txs]
        vectors = self._embedder.embed(contents)
        for tx, content, vec in zip(txs, contents, vectors, strict=True):
            self._store.upsert_tx(
                env=self._env,
                user_id=self._user_id,
                tx_id=int(tx["id"]),
                tx_date=str(tx.get("tx_date") or ""),
                content=content,
                embedding=vec,
                metadata={
                    "tx_type": str(tx.get("tx_type") or ""),
                    "amount": tx.get("amount"),
                    "note": str(tx.get("note") or ""),
                    "month_key": str(tx.get("month_key") or ""),
                    "category_id": _m2o_id(tx.get("category_id")),
                    "wallet_id": _m2o_id(tx.get("wallet_id")),
                },
            )
        return len(txs)

    def search(self, query: str, *, top_k: int = 5) -> list[PfTxHit]:
        """Tim giao dich tuong tu - PRE-FILTER user_id+env o tang store."""
        if not query.strip():
            return []
        top_k = max(1, min(int(top_k), _TOP_K_MAX))
        vec = self._embedder.embed([query])[0]
        return self._store.search(
            env=self._env,
            user_id=self._user_id,
            query_vector=vec,
            top_k=top_k,
            max_distance=self._max_distance,
        )
