"""Store protocols + in-memory impls cho Admin Console.

Doc audit (AuditReader) va cau hinh egress (EgressConfigStore) co 2 hien thuc:
in-memory (dev/test, khong co DATABASE_URL) va Postgres (store/pg.py).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from odoo_governed.audit.logger import AuditEntry, InMemoryAuditStore


@dataclass(frozen=True)
class AuditListFilters:
    """Bo loc chung cho Audit Log Viewer."""

    env: str
    ts_from: datetime
    ts_to: datetime
    decision: str | None = None
    tool_name: str | None = None
    caller_role: str | None = None
    search: str | None = None
    limit: int = 200
    offset: int = 0


class AuditReader(Protocol):
    """Doc audit_logs phuc vu Admin API (SELECT only)."""

    def list_entries(self, filters: AuditListFilters) -> tuple[list[dict[str, Any]], int]: ...

    def decision_counts(self, filters: AuditListFilters) -> dict[str, int]: ...

    def stats_24h(self, env: str, since: datetime) -> dict[str, int]: ...

    def hourly_series(self, env: str, since: datetime) -> list[dict[str, Any]]: ...


def entry_to_dict(e: AuditEntry) -> dict[str, Any]:
    """AuditEntry -> dict dung schema audit_logs (jsonable)."""
    return {
        "audit_id": None,
        "trace_id": e.trace_id,
        "timestamp_utc": e.timestamp_utc.isoformat(),
        "env": e.env,
        "caller_id": e.caller_id,
        "caller_role": e.caller_role,
        "tool_name": e.tool_name,
        "tool_tier": e.tool_tier,
        "input_sha256": e.input_sha256,
        "sanitized_args": e.sanitized_args,
        "policy_decision": e.policy_decision,
        "deny_reason": e.deny_reason,
        "odoo_model": e.odoo_model,
        "odoo_record_id": e.odoo_record_id,
        "citations_used": e.citations_used,
        "egress_provider": e.egress_provider,
        "latency_ms": e.latency_ms,
        "status": e.status,
        "error_code": e.error_code,
    }


class InMemoryAuditReader:
    """AuditReader doc tu InMemoryAuditStore.entries."""

    def __init__(self, store: InMemoryAuditStore) -> None:
        self._store = store

    def _match(self, f: AuditListFilters) -> list[AuditEntry]:
        out = []
        for e in self._store.entries:
            if e.env != f.env or not (f.ts_from <= e.timestamp_utc <= f.ts_to):
                continue
            if f.decision and e.policy_decision != f.decision:
                continue
            if f.tool_name and e.tool_name != f.tool_name:
                continue
            if f.caller_role and e.caller_role != f.caller_role:
                continue
            if f.search:
                q = f.search.lower()
                if q not in e.trace_id.lower() and q not in e.caller_id.lower():
                    continue
            out.append(e)
        return sorted(out, key=lambda e: e.timestamp_utc, reverse=True)

    def list_entries(self, filters: AuditListFilters) -> tuple[list[dict[str, Any]], int]:
        matched = self._match(filters)
        rows = [entry_to_dict(e) for e in matched[filters.offset : filters.offset + filters.limit]]
        return rows, len(matched)

    def decision_counts(self, filters: AuditListFilters) -> dict[str, int]:
        base = AuditListFilters(
            env=filters.env,
            ts_from=filters.ts_from,
            ts_to=filters.ts_to,
            tool_name=filters.tool_name,
            caller_role=filters.caller_role,
            search=filters.search,
        )
        counts: dict[str, int] = {}
        for e in self._match(base):
            counts[e.policy_decision] = counts.get(e.policy_decision, 0) + 1
        return counts

    def stats_24h(self, env: str, since: datetime) -> dict[str, int]:
        stats: dict[str, int] = {}
        for e in self._store.entries:
            if e.env == env and e.timestamp_utc >= since:
                stats[e.policy_decision] = stats.get(e.policy_decision, 0) + 1
        return stats

    def hourly_series(self, env: str, since: datetime) -> list[dict[str, Any]]:
        buckets: dict[datetime, dict[str, int]] = {}
        for e in self._store.entries:
            if e.env != env or e.timestamp_utc < since:
                continue
            hr = e.timestamp_utc.replace(minute=0, second=0, microsecond=0)
            b = buckets.setdefault(hr, {"allow": 0, "blocked": 0})
            b["allow" if e.policy_decision == "ALLOW" else "blocked"] += 1
        return [
            {"hour": hr, "allow": v["allow"], "blocked": v["blocked"]} for hr, v in sorted(buckets.items())
        ]


@dataclass
class EgressConfigRecord:
    """1 row `admin_egress_config` (migration 0003)."""

    env: str
    data_egress_policy: str
    extractor_model: str = ""
    openrouter_key_enc: str | None = None
    openrouter_key_masked: str | None = None
    openrouter_key_updated_at: datetime | None = None
    updated_by: str = ""
    updated_at: datetime | None = field(default=None)


class EgressConfigStore(Protocol):
    """Nguon doc/ghi cau hinh egress do admin dat (1 row/env)."""

    def get(self, env: str) -> EgressConfigRecord | None: ...

    def put(self, record: EgressConfigRecord) -> None: ...


class InMemoryEgressConfigStore:
    """EgressConfigStore in-memory cho unit test / dev khong DB."""

    def __init__(self) -> None:
        self._rows: dict[str, EgressConfigRecord] = {}

    def get(self, env: str) -> EgressConfigRecord | None:
        return self._rows.get(env)

    def put(self, record: EgressConfigRecord) -> None:
        record.updated_at = datetime.now(UTC)
        self._rows[record.env] = record
