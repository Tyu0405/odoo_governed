"""Immutable Audit Logger (FR-MCP-05).

Ghi 100% loi goi (ALLOW / DENY / KILL_SWITCH_BLOCKED / ERROR) vao bang
`audit_logs` append-only. Quyen DB cua app chi INSERT, SELECT (migrations/0001).
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from odoo_governed.audit.redactor import sanitize_args


def new_trace_id() -> str:
    """Sinh trace_id dang trc_<uuid> cho moi loi goi."""
    return "trc_" + uuid.uuid4().hex[:24]


def _input_hash(args: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(args, sort_keys=True, default=str).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AuditEntry:
    """Mot dong audit tuong ung schema `audit_logs`."""

    trace_id: str
    timestamp_utc: datetime
    env: str
    caller_id: str
    caller_role: str
    tool_name: str
    tool_tier: str
    input_sha256: str
    sanitized_args: dict[str, Any]
    policy_decision: str  # ALLOW | DENY | KILL_SWITCH_BLOCKED
    latency_ms: int
    status: str  # SUCCESS | BLOCKED | ERROR
    deny_reason: str | None = None
    odoo_model: str | None = None
    odoo_record_id: int | None = None
    citations_used: list[dict[str, Any]] = field(default_factory=list)
    egress_provider: str = "local"
    error_code: str | None = None


class AuditStore(Protocol):
    """Append-only sink cho audit entries (Postgres hoac in-memory)."""

    def append(self, entry: AuditEntry) -> None:
        """INSERT 1 dong; khong bao gio UPDATE/DELETE."""
        ...


class InMemoryAuditStore:
    """AuditStore in-memory cho unit test."""

    def __init__(self) -> None:
        self.entries: list[AuditEntry] = []

    def append(self, entry: AuditEntry) -> None:
        self.entries.append(entry)


class AuditLogger:
    """Builder + writer cho audit entries (sanitized truoc khi ghi)."""

    def __init__(self, store: AuditStore, *, egress_provider: str = "local") -> None:
        self._store = store
        self._egress_provider = egress_provider

    def set_egress_provider(self, provider: str) -> None:
        """Cap nhat provider ghi vao audit_logs khi egress policy doi runtime."""
        self._egress_provider = provider

    def record(
        self,
        *,
        trace_id: str,
        env: str,
        caller_id: str,
        caller_role: str,
        tool_name: str,
        tool_tier: str,
        args: dict[str, Any],
        policy_decision: str,
        status: str,
        started_monotonic: float,
        deny_reason: str | None = None,
        error_code: str | None = None,
        odoo_model: str | None = None,
        odoo_record_id: int | None = None,
        citations_used: list[dict[str, Any]] | None = None,
    ) -> AuditEntry:
        entry = AuditEntry(
            trace_id=trace_id,
            timestamp_utc=datetime.now(UTC),
            env=env,
            caller_id=caller_id,
            caller_role=caller_role,
            tool_name=tool_name,
            tool_tier=tool_tier,
            input_sha256=_input_hash(args),
            sanitized_args=sanitize_args(args),
            policy_decision=policy_decision,
            deny_reason=deny_reason,
            odoo_model=odoo_model,
            odoo_record_id=odoo_record_id,
            citations_used=citations_used or [],
            egress_provider=self._egress_provider,
            latency_ms=int((time.monotonic() - started_monotonic) * 1000),
            status=status,
            error_code=error_code,
        )
        self._store.append(entry)
        return entry
