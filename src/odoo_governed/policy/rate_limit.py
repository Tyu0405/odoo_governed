"""Rate limiting theo (caller_id, tool_tier) - sliding window in-memory.

Mac dinh: 60 req/phut Tier 0 Read, 15 req/phut Tier 1 Draft (FR-MCP-04).
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable


class RateLimiter:
    """Sliding-window limiter in-memory (per-process)."""

    def __init__(
        self, *, tier0_rpm: int = 60, tier1_rpm: int = 15, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._limits = {"tier0_read": tier0_rpm, "tier1_draft": tier1_rpm, "admin_control": 30}
        self._hits: dict[tuple[str, str], deque[float]] = {}
        self._clock = clock

    def limit_for(self, tier: str) -> int:
        return self._limits.get(tier, 30)

    def check(self, caller_id: str, tier: str) -> bool:
        """True neu duoc phep; False neu vuot gioi han."""
        now = self._clock()
        key = (caller_id, tier)
        window = self._hits.setdefault(key, deque())
        while window and now - window[0] >= 60.0:
            window.popleft()
        if len(window) >= self.limit_for(tier):
            return False
        window.append(now)
        return True
