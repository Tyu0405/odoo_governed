"""Postgres stores dung psycopg 3. Moi store map dung schema trong migrations/."""

from __future__ import annotations

import json
from typing import Any

import psycopg

from odoo_governed.audit.logger import AuditEntry
from odoo_governed.auth.keys import ApiKeyRecord
from odoo_governed.policy.killswitch import FlagState
from odoo_governed.server.jobs import IngestionJob


class PostgresFlagStore:
    """Doc/ghi `control_flags` cho kill switch."""

    def __init__(self, conninfo: str) -> None:
        self._conninfo = conninfo

    def list_enabled(self, env: str) -> list[FlagState]:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT flag_key, env, is_enabled, reason, updated_by "
                "FROM control_flags WHERE env = %s AND is_enabled = TRUE",
                (env,),
            )
            return [
                FlagState(flag_key=r[0], env=r[1], is_enabled=r[2], reason=r[3], updated_by=r[4])
                for r in cur.fetchall()
            ]

    def set_flag(self, flag_key: str, env: str, enabled: bool, *, reason: str, actor: str) -> None:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO control_flags (flag_key, env, is_enabled, reason, updated_by, updated_at) "
                "VALUES (%s, %s, %s, %s, %s, NOW()) "
                "ON CONFLICT (flag_key) DO UPDATE SET is_enabled = EXCLUDED.is_enabled, "
                "reason = EXCLUDED.reason, updated_by = EXCLUDED.updated_by, updated_at = NOW()",
                (flag_key, env, enabled, reason, actor),
            )


class PostgresAuditStore:
    """Append-only: chi INSERT vao audit_logs (app role bi revoke UPDATE/DELETE)."""

    def __init__(self, conninfo: str) -> None:
        self._conninfo = conninfo

    def append(self, e: AuditEntry) -> None:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO audit_logs (trace_id, env, caller_id, caller_role, tool_name, "
                "tool_tier, input_sha256, sanitized_args, policy_decision, deny_reason, "
                "odoo_model, odoo_record_id, citations_used, egress_provider, latency_ms, "
                "status, error_code) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    e.trace_id,
                    e.env,
                    e.caller_id,
                    e.caller_role,
                    e.tool_name,
                    e.tool_tier,
                    e.input_sha256,
                    json.dumps(e.sanitized_args),
                    e.policy_decision,
                    e.deny_reason,
                    e.odoo_model,
                    e.odoo_record_id,
                    json.dumps(e.citations_used),
                    e.egress_provider,
                    e.latency_ms,
                    e.status,
                    e.error_code,
                ),
            )


class PostgresKeyStore:
    """Tra cuu `api_keys` theo SHA-256 hash."""

    def __init__(self, conninfo: str) -> None:
        self._conninfo = conninfo

    def lookup(self, key_sha256: str) -> ApiKeyRecord | None:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT key_id::text, env, key_sha256, caller_id, caller_role, is_active, "
                "expires_at FROM api_keys WHERE key_sha256 = %s",
                (key_sha256,),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return ApiKeyRecord(
            key_id=row[0],
            env=row[1],
            key_sha256=row[2],
            caller_id=row[3],
            caller_role=row[4],
            is_active=row[5],
            expires_at=row[6],
        )


class PostgresJobStore:
    """Doc/ghi `ingestion_jobs` (UNIQUE env+idempotency_key)."""

    def __init__(self, conninfo: str) -> None:
        self._conninfo = conninfo

    _COLS = (
        "job_id::text, env, idempotency_key, doc_kind, source_channel, status, "
        "source_filename, extracted_payload, warnings, odoo_model, odoo_record_id, "
        "hitl_status, trace_id"
    )

    def _to_job(self, r: Any) -> IngestionJob:
        return IngestionJob(
            job_id=r[0],
            env=r[1],
            idempotency_key=r[2],
            doc_kind=r[3],
            source_channel=r[4],
            status=r[5],
            source_filename=r[6],
            extracted_payload=r[7],
            warnings=list(r[8] or []),
            odoo_model=r[9],
            odoo_record_id=r[10],
            hitl_status=r[11],
            trace_id=r[12],
        )

    _SELECT_BY_IDEM = (
        "SELECT job_id::text, env, idempotency_key, doc_kind, source_channel, status, "
        "source_filename, extracted_payload, warnings, odoo_model, odoo_record_id, "
        "hitl_status, trace_id FROM ingestion_jobs WHERE env = %s AND idempotency_key = %s"
    )
    _SELECT_BY_ID = (
        "SELECT job_id::text, env, idempotency_key, doc_kind, source_channel, status, "
        "source_filename, extracted_payload, warnings, odoo_model, odoo_record_id, "
        "hitl_status, trace_id FROM ingestion_jobs WHERE job_id = %s"
    )

    def get_by_idempotency_key(self, env: str, key: str) -> IngestionJob | None:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(self._SELECT_BY_IDEM, (env, key))
            row = cur.fetchone()
        return self._to_job(row) if row else None

    def get_by_id(self, job_id: str) -> IngestionJob | None:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(self._SELECT_BY_ID, (job_id,))
            row = cur.fetchone()
        return self._to_job(row) if row else None

    def insert(self, job: IngestionJob) -> IngestionJob:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO ingestion_jobs (job_id, env, idempotency_key, doc_kind, "
                "source_channel, source_filename, status, extracted_payload, warnings, "
                "odoo_model, odoo_record_id, hitl_status, trace_id) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    job.job_id,
                    job.env,
                    job.idempotency_key,
                    job.doc_kind,
                    job.source_channel,
                    job.source_filename,
                    job.status,
                    json.dumps(job.extracted_payload) if job.extracted_payload else None,
                    json.dumps(job.warnings),
                    job.odoo_model,
                    job.odoo_record_id,
                    job.hitl_status,
                    job.trace_id,
                ),
            )
        return job

    def update(self, job: IngestionJob) -> None:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE ingestion_jobs SET status=%s, extracted_payload=%s, warnings=%s, "
                "odoo_model=%s, odoo_record_id=%s, hitl_status=%s, updated_at=NOW() "
                "WHERE job_id=%s",
                (
                    job.status,
                    json.dumps(job.extracted_payload) if job.extracted_payload else None,
                    json.dumps(job.warnings),
                    job.odoo_model,
                    job.odoo_record_id,
                    job.hitl_status,
                    job.job_id,
                ),
            )
