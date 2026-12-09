"""Ingestion job store theo bang `ingestion_jobs` (FR-DOC-02/09)."""

from __future__ import annotations

import threading
import time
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
    updated_at: float = 0.0  # epoch giay - de phat hien job PROCESSING ket


class JobConflictError(ValueError):
    """Trung (env, idempotency_key) khi insert - request song song/retry (FR-DOC-02)."""


class IngestionJobStore(Protocol):
    """Store cho ingestion_jobs; UNIQUE(env, idempotency_key)."""

    def get_by_idempotency_key(self, env: str, key: str) -> IngestionJob | None: ...

    def get_by_id(self, job_id: str) -> IngestionJob | None: ...

    def insert(self, job: IngestionJob) -> IngestionJob:
        """Insert job moi; raise neu trung (env, idempotency_key)."""
        ...

    def update(self, job: IngestionJob) -> None: ...

    def try_takeover(self, job_id: str, stale_after_s: float) -> bool:
        """Reclaim NGUYEN TU job FAILED hoac PROCESSING ket qua `stale_after_s`.

        Tra True neu request nay gianh duoc quyen xu ly tiep; False neu job
        da sang trang thai khac hoac request khac da reclaim truoc. Bat buoc
        conditional update (rowcount) de 2 request song song khong cung
        reclaim -> khong tao 2 ban nhap (TC-SEC-06, NFR-02).
        """
        ...


def new_job_id() -> str:
    return str(uuid.uuid4())


class InMemoryJobStore:
    """JobStore in-memory cho unit test; giu nguyen semantics UNIQUE."""

    def __init__(self) -> None:
        self._by_idem: dict[tuple[str, str], IngestionJob] = {}
        self._by_id: dict[str, IngestionJob] = {}
        self._lock = threading.Lock()

    def get_by_idempotency_key(self, env: str, key: str) -> IngestionJob | None:
        return self._by_idem.get((env, key))

    def get_by_id(self, job_id: str) -> IngestionJob | None:
        return self._by_id.get(job_id)

    def insert(self, job: IngestionJob) -> IngestionJob:
        k = (job.env, job.idempotency_key)
        with self._lock:
            if k in self._by_idem:
                raise JobConflictError(f"Trung (env, idempotency_key): {job.idempotency_key}")
            job.updated_at = time.time()
            self._by_idem[k] = job
            self._by_id[job.job_id] = job
        return job

    def update(self, job: IngestionJob) -> None:
        with self._lock:
            job.updated_at = time.time()
            self._by_idem[(job.env, job.idempotency_key)] = job
            self._by_id[job.job_id] = job

    def try_takeover(self, job_id: str, stale_after_s: float) -> bool:
        now = time.time()
        with self._lock:
            job = self._by_id.get(job_id)
            if job is None:
                return False
            reclaimable = job.status == "FAILED" or (
                job.status == "PROCESSING" and now - job.updated_at > stale_after_s
            )
            if not reclaimable:
                return False
            job.status = "PROCESSING"
            job.trace_id = ""
            job.updated_at = now
            return True
