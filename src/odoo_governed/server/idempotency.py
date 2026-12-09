"""Idempotency store cho tool ghi pf_* (quick_add_transaction khong idempotent).

Moi lenh ghi da duyet mang `idempotency_key` (confirm_id cua luot HITL).
Server ghi nhan da thuc thi: replay cung (env, scope, tool, key) tra lai
ket qua cu, KHONG ghi lan hai - chong LangGraph node-replay va retry client.

`scope` la scoped_key_id cua user -> key idempotent cua user A khong the
an ket qua hay su dung cua user B.
"""

from __future__ import annotations

from typing import Any, Protocol


class PfWriteIdempotencyStore(Protocol):
    """Luu ket qua ghi theo (env, scope, tool, key)."""

    def get(self, env: str, scope: str, tool_name: str, key: str) -> dict[str, Any] | None: ...

    def put(self, env: str, scope: str, tool_name: str, key: str, result: dict[str, Any]) -> None: ...


class InMemoryPfWriteIdempotencyStore:
    """In-memory cho test/sandbox khong DB."""

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str, str, str], dict[str, Any]] = {}

    def get(self, env: str, scope: str, tool_name: str, key: str) -> dict[str, Any] | None:
        return self._rows.get((env, scope, tool_name, key))

    def put(self, env: str, scope: str, tool_name: str, key: str, result: dict[str, Any]) -> None:
        self._rows.setdefault((env, scope, tool_name, key), result)
