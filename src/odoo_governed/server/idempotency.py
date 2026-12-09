"""Idempotency store cho tool ghi pf_* (quick_add_transaction khong idempotent).

Moi lenh ghi da duyet mang `idempotency_key` (confirm_id cua luot HITL).
Claim-first chong race: `claim()` chen hang pending truoc - chi ben gianh duoc
key moi thuc thi ghi roi `complete()` dien ket qua. Ben thua key doc lai:
result non-NULL -> tra ket qua cu (replay, KHONG ghi lan hai); NULL -> request
khac dang xu ly -> khong ghi. Chong LangGraph node-replay, retry client va
2 request dong thoi.

`scope` la scoped_key_id cua user -> key idempotent cua user A khong the
an ket qua hay su dung cua user B.
"""

from __future__ import annotations

import threading
from typing import Any, Literal, NamedTuple, Protocol


class PfWriteClaim(NamedTuple):
    """Ket qua claim mot (env, scope, tool, key).

    - "claimed": caller gianh duoc key -> thuc thi ghi roi goi `complete()`.
    - "replay": key da ghi xong truoc do -> tra lai `result` cu.
    - "pending": request khac dang thuc thi cung key -> khong ghi.
    """

    status: Literal["claimed", "replay", "pending"]
    result: dict[str, Any] | None = None


class PfWriteIdempotencyStore(Protocol):
    """Luu ket qua ghi theo (env, scope, tool, key) theo co che claim-first."""

    def claim(self, env: str, scope: str, tool_name: str, key: str) -> PfWriteClaim: ...

    def complete(self, env: str, scope: str, tool_name: str, key: str, result: dict[str, Any]) -> None: ...

    def get(self, env: str, scope: str, tool_name: str, key: str) -> dict[str, Any] | None: ...


class InMemoryPfWriteIdempotencyStore:
    """In-memory cho test/sandbox khong DB; lock bao ve claim nguyen tu."""

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str, str, str], dict[str, Any] | None] = {}
        self._lock = threading.Lock()

    def claim(self, env: str, scope: str, tool_name: str, key: str) -> PfWriteClaim:
        k = (env, scope, tool_name, key)
        with self._lock:
            if k not in self._rows:
                self._rows[k] = None  # pending: danh dau da gianh key
                return PfWriteClaim("claimed")
            result = self._rows[k]
        return PfWriteClaim("pending") if result is None else PfWriteClaim("replay", result)

    def complete(self, env: str, scope: str, tool_name: str, key: str, result: dict[str, Any]) -> None:
        with self._lock:
            self._rows[(env, scope, tool_name, key)] = result

    def get(self, env: str, scope: str, tool_name: str, key: str) -> dict[str, Any] | None:
        return self._rows.get((env, scope, tool_name, key))
