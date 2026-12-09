"""Kill Switch 3 muc doc tu bang `control_flags` (FR-MCP-06, NFR-03).

- GLOBAL_READ_ONLY   : chan moi Tier 1 write; Tier 0 van chay.
- TOOL_DISABLE:<tool>: chan rieng 1 tool.
- FULL_SHUTDOWN      : chan toan bo tool (chi /healthz + admin con sống).

Cache toi da 2s; FAIL-CLOSED khi khong doc duoc store.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from typing import Protocol

GLOBAL_READ_ONLY = "GLOBAL_READ_ONLY"
FULL_SHUTDOWN = "FULL_SHUTDOWN"
TOOL_DISABLE_PREFIX = "TOOL_DISABLE:"


class KillSwitchLevel(Enum):
    NONE = "NONE"
    GLOBAL_READ_ONLY = "GLOBAL_READ_ONLY"
    TOOL_DISABLE = "TOOL_DISABLE"
    FULL_SHUTDOWN = "FULL_SHUTDOWN"


@dataclass(frozen=True)
class FlagState:
    flag_key: str
    env: str
    is_enabled: bool
    reason: str = ""
    updated_by: str = ""
    updated_at: str = ""


class FlagStore(Protocol):
    """Nguon doc/ghi control_flags (Postgres hoac in-memory)."""

    def list_enabled(self, env: str) -> list[FlagState]:
        """Tra ve cac flag dang bat cho env."""
        ...

    def set_flag(self, flag_key: str, env: str, enabled: bool, *, reason: str, actor: str) -> None:
        """Bat/tat flag."""
        ...


class InMemoryFlagStore:
    """FlagStore in-memory cho unit test."""

    def __init__(self) -> None:
        self._flags: dict[tuple[str, str], FlagState] = {}

    def list_enabled(self, env: str) -> list[FlagState]:
        return [f for (k, e), f in self._flags.items() if e == env and f.is_enabled]

    def list_all(self, env: str) -> list[FlagState]:
        """Moi flag cua env (ca enabled/disabled) - cho Admin Console."""
        return [f for (k, e), f in self._flags.items() if e == env]

    def set_flag(self, flag_key: str, env: str, enabled: bool, *, reason: str, actor: str) -> None:
        self._flags[(flag_key, env)] = FlagState(
            flag_key=flag_key,
            env=env,
            is_enabled=enabled,
            reason=reason,
            updated_by=actor,
            updated_at=datetime.now(UTC).isoformat(),
        )


@dataclass(frozen=True)
class KillSwitchVerdict:
    allowed: bool
    level: KillSwitchLevel = KillSwitchLevel.NONE
    flag_key: str = ""
    reason: str = ""


class KillSwitch:
    """Danh gia kill switch cho moi loi goi tool. Fail-closed khi store loi."""

    def __init__(
        self, store: FlagStore, *, cache_ttl: float = 2.0, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._store = store
        self._cache_ttl = cache_ttl
        self._clock = clock
        self._cache: dict[str, tuple[float, list[FlagState]]] = {}
        self._store_error = False

    def _flags(self, env: str) -> list[FlagState] | None:
        """Doc flags co cache <= ttl. None neu store loi (fail-closed)."""
        now = self._clock()
        cached = self._cache.get(env)
        if cached and now - cached[0] < self._cache_ttl:
            return cached[1]
        try:
            flags = self._store.list_enabled(env)
        except Exception:
            self._store_error = True
            return None
        self._store_error = False
        self._cache[env] = (now, flags)
        return flags

    def invalidate_cache(self) -> None:
        self._cache.clear()

    def evaluate(self, tool_name: str, tier: str, env: str) -> KillSwitchVerdict:
        flags = self._flags(env)
        if flags is None:
            # Fail-closed: khong doc duoc control_flags -> chan het.
            return KillSwitchVerdict(
                False,
                KillSwitchLevel.FULL_SHUTDOWN,
                "STORE_UNREACHABLE",
                "Khong doc duoc control_flags - fail closed",
            )
        for f in flags:
            if f.flag_key == FULL_SHUTDOWN:
                return KillSwitchVerdict(False, KillSwitchLevel.FULL_SHUTDOWN, f.flag_key, f.reason)
        for f in flags:
            if f.flag_key == GLOBAL_READ_ONLY and tier == "tier1_draft":
                return KillSwitchVerdict(False, KillSwitchLevel.GLOBAL_READ_ONLY, f.flag_key, f.reason)
        for f in flags:
            if f.flag_key == f"{TOOL_DISABLE_PREFIX}{tool_name}":
                return KillSwitchVerdict(False, KillSwitchLevel.TOOL_DISABLE, f.flag_key, f.reason)
        return KillSwitchVerdict(True)
