"""Ingestion job store theo bang `ingestion_jobs` (FR-DOC-02/09)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class IngestionJob:
    job_id: str
    env: str
    idempotency_key: str
    doc_kind: str  # 'vendor_bill' | 'crm_rfq'
    source_channel: str
    status: str  # PROCESSING | COMPLETED | DUPLICATE_DETECTED | NEEDS_TRIAGE | FAILED
    source_filename: str | None = None
    extracted_payload: dict[str, Any] | None = None
    warnings: list[str] = field(default_factory=list)
    odoo_model: str | None = None
    odoo_record_id: int | None = None
    hitl_status: str = "PENDING_REVIEW"
    trace_id: str = ""


class IngestionJobStore(Protocol):
    """Store cho ingestion_jobs; UNIQUE(env, idempotency_key)."""

    def get_by_idempotency_key(self, env: str, key: str) -> IngestionJob | None: ...

    def get_by_id(self, job_id: str) -> IngestionJob | None: ...

    def insert(self, job: IngestionJob) -> IngestionJob:
        """Insert job moi; raise neu trung (env, idempotency_key)."""
        ...

    def update(self, job: IngestionJob) -> None: ...


def new_job_id() -> str:
    return str(uuid.uuid4())


class InMemoryJobStore:
    """JobStore in-memory cho unit test; giu nguyen semantics UNIQUE."""

    def __init__(self) -> None:
        self._by_idem: dict[tuple[str, str], IngestionJob] = {}
        self._by_id: dict[str, IngestionJob] = {}

    def get_by_idempotency_key(self, env: str, key: str) -> IngestionJob | None:
        return self._by_idem.get((env, key))

    def get_by_id(self, job_id: str) -> IngestionJob | None:
        return self._by_id.get(job_id)

    def insert(self, job: IngestionJob) -> IngestionJob:
        k = (job.env, job.idempotency_key)
        if k in self._by_idem:
            raise ValueError(f"Trung (env, idempotency_key): {job.idempotency_key}")
        self._by_idem[k] = job
        self._by_id[job.job_id] = job
        return job

    def update(self, job: IngestionJob) -> None:
        self._by_idem[(job.env, job.idempotency_key)] = job
        self._by_id[job.job_id] = job
