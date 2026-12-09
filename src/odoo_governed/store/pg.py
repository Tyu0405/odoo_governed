"""Postgres stores dung psycopg 3. Moi store map dung schema trong migrations/."""

from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

if TYPE_CHECKING:
    from odoo_governed.admin.stores import AuditListFilters, EgressConfigRecord

from odoo_governed.audit.logger import AuditEntry
from odoo_governed.auth.keys import ApiKeyRecord
from odoo_governed.errors import ErrorCode, GovernedError
from odoo_governed.policy.killswitch import FlagState
from odoo_governed.rag.retrieval import FTS_SQL, VECTOR_SQL, RetrievedChunk
from odoo_governed.rag.store import ChunkInsert, ChunkRow, RagDocMeta, RagDocRecord
from odoo_governed.server.idempotency import PfWriteClaim
from odoo_governed.server.jobs import IngestionJob, JobConflictError

# Cot embedding trong migrations/0001_init.sql la vector(1024) - moi embedder
# phai khop dung dim nay, loi ro rang thay vi Postgres bao vector mismatch.
SCHEMA_EMBEDDING_DIM = 1024


def check_embedding_dim(dim: int) -> None:
    """Fail fast khi EMBEDDING_DIM khong khop schema vector(N) hien tai."""
    if dim != SCHEMA_EMBEDDING_DIM:
        raise GovernedError(
            ErrorCode.VALIDATION_ERROR,
            f"EMBEDDING_DIM={dim} khong khop schema rag_chunks.embedding "
            f"vector({SCHEMA_EMBEDDING_DIM}) - doi model embedding hoac "
            "them migration doi cot truoc khi dung",
        )


def _vec_literal(vec: list[float]) -> str:
    """Serialize vector sang literal pgvector '[x,y,...]' (cast ::vector o SQL)."""
    return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"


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

    def list_all(self, env: str) -> list[FlagState]:
        """Moi flag cua env (ca enabled/disabled) - cho Admin Console."""
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT flag_key, env, is_enabled, reason, updated_by, updated_at::text "
                "FROM control_flags WHERE env = %s ORDER BY flag_key",
                (env,),
            )
            return [
                FlagState(
                    flag_key=r[0],
                    env=r[1],
                    is_enabled=r[2],
                    reason=r[3],
                    updated_by=r[4],
                    updated_at=r[5] or "",
                )
                for r in cur.fetchall()
            ]


class PostgresAuditStore:
    """Append-only: chi INSERT vao audit_logs (app role bi revoke UPDATE/DELETE)."""

    def __init__(self, conninfo: str) -> None:
        self._conninfo = conninfo

    def append(self, e: AuditEntry) -> None:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO audit_logs (trace_id, timestamp_utc, env, caller_id, caller_role, "
                "tool_name, tool_tier, input_sha256, sanitized_args, policy_decision, deny_reason, "
                "odoo_model, odoo_record_id, citations_used, egress_provider, latency_ms, "
                "status, error_code) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    e.trace_id,
                    e.timestamp_utc,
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
                "expires_at, created_at FROM api_keys WHERE key_sha256 = %s",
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
            created_at=row[7],
        )

    # ---------- Admin ops (Admin Console) ----------

    _KEY_COLS = "key_id::text, env, key_sha256, caller_id, caller_role, is_active, expires_at, created_at"

    def list_keys(self, env: str) -> list[ApiKeyRecord]:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {self._KEY_COLS} FROM api_keys WHERE env = %s ORDER BY created_at",  # noqa: S608 - hang cung
                (env,),
            )
            return [
                ApiKeyRecord(
                    key_id=r[0],
                    env=r[1],
                    key_sha256=r[2],
                    caller_id=r[3],
                    caller_role=r[4],
                    is_active=r[5],
                    expires_at=r[6],
                    created_at=r[7],
                )
                for r in cur.fetchall()
            ]

    def insert_key(self, record: ApiKeyRecord) -> str:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO api_keys (env, key_sha256, caller_id, caller_role, expires_at) "
                "VALUES (%s, %s, %s, %s, %s) RETURNING key_id::text",
                (
                    record.env,
                    record.key_sha256,
                    record.caller_id,
                    record.caller_role,
                    record.expires_at,
                ),
            )
            row = cur.fetchone()
        return row[0] if row else ""

    def revoke_key(self, key_id: str) -> bool:
        try:
            UUID(key_id)
        except ValueError:
            return False
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute("UPDATE api_keys SET is_active = FALSE WHERE key_id = %s", (key_id,))
            return cur.rowcount == 1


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
        try:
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
        except psycopg.errors.UniqueViolation as exc:
            raise JobConflictError(f"Trung (env, idempotency_key): {job.idempotency_key}") from exc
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

    def try_takeover(self, job_id: str, stale_after_s: float) -> bool:
        """Reclaim nguyen tu: UPDATE co dieu kien, kiem rowcount (TC-SEC-06).

        Chi thang khi job dang FAILED, hoac PROCESSING ma updated_at qua
        `stale_after_s` giay (request cu chet giua chung - NFR-02).
        """
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE ingestion_jobs SET status='PROCESSING', trace_id='', "
                "updated_at=NOW() WHERE job_id=%s AND ("
                "  status='FAILED' OR (status='PROCESSING' AND "
                "  updated_at < NOW() - make_interval(secs => %s))"
                ")",
                (job_id, stale_after_s),
            )
            return cur.rowcount == 1


_DOC_COLS = (
    "doc_id::text, env, title, version, doc_type, visibility, allowed_roles, "
    "source_uri, content_sha256, effective_date, embedding_model, embedding_dim, is_active"
)


class PostgresRagStore:
    """Doc/ghi `rag_documents` + `rag_chunks` tren pgvector (FR-RAG-01/02/03)."""

    def __init__(self, conninfo: str) -> None:
        self._conninfo = conninfo

    @staticmethod
    def _to_doc(r: dict[str, Any]) -> RagDocRecord:
        return RagDocRecord(
            doc_id=r["doc_id"],
            env=r["env"],
            meta=RagDocMeta(
                title=r["title"],
                doc_type=r["doc_type"],
                visibility=r["visibility"],
                allowed_roles=tuple(r["allowed_roles"] or ()),
                version=r["version"],
                source_uri=r["source_uri"],
                content_sha256=r["content_sha256"],
                effective_date=str(r["effective_date"]) if r["effective_date"] else None,
            ),
            embedding_model=r["embedding_model"],
            embedding_dim=r["embedding_dim"],
            is_active=r["is_active"],
        )

    # ---------- documents ----------

    def find_document(self, env: str, content_sha256: str, version: str) -> RagDocRecord | None:
        with psycopg.connect(self._conninfo) as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"SELECT {_DOC_COLS} FROM rag_documents "  # noqa: S608 - _DOC_COLS la hang cung
                "WHERE env = %s AND content_sha256 = %s AND version = %s",
                (env, content_sha256, version),
            )
            row = cur.fetchone()
        return self._to_doc(row) if row else None

    def find_document_by_source(self, env: str, source_uri: str) -> RagDocRecord | None:
        with psycopg.connect(self._conninfo) as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"SELECT {_DOC_COLS} FROM rag_documents "  # noqa: S608 - _DOC_COLS la hang cung
                "WHERE env = %s AND source_uri = %s ORDER BY created_at DESC LIMIT 1",
                (env, source_uri),
            )
            row = cur.fetchone()
        return self._to_doc(row) if row else None

    def insert_document(self, env: str, meta: RagDocMeta, *, embedding_model: str, embedding_dim: int) -> str:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO rag_documents (env, title, version, doc_type, visibility, "
                "allowed_roles, source_uri, content_sha256, embedding_model, embedding_dim, "
                "effective_date) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING doc_id",
                (
                    env,
                    meta.title,
                    meta.version,
                    meta.doc_type,
                    meta.visibility,
                    list(meta.allowed_roles),
                    meta.source_uri,
                    meta.content_sha256,
                    embedding_model,
                    embedding_dim,
                    meta.effective_date,
                ),
            )
            row = cur.fetchone()
        return str(row[0]) if row else ""

    def update_document(self, doc_id: str, meta: RagDocMeta) -> None:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE rag_documents SET title=%s, version=%s, doc_type=%s, visibility=%s, "
                "allowed_roles=%s, source_uri=%s, content_sha256=%s, effective_date=%s "
                "WHERE doc_id=%s",
                (
                    meta.title,
                    meta.version,
                    meta.doc_type,
                    meta.visibility,
                    list(meta.allowed_roles),
                    meta.source_uri,
                    meta.content_sha256,
                    meta.effective_date,
                    doc_id,
                ),
            )

    def update_embedding_meta(self, doc_id: str, model: str, dim: int) -> None:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE rag_documents SET embedding_model=%s, embedding_dim=%s WHERE doc_id=%s",
                (model, dim, doc_id),
            )

    def save_document(
        self,
        env: str,
        meta: RagDocMeta,
        *,
        embedding_model: str,
        embedding_dim: int,
        chunks: list[ChunkInsert],
        existing_doc_id: str | None = None,
    ) -> str:
        """Insert/update doc + toan bo chunks trong 1 transaction (atomic).

        Loi giua chung rollback het - khong bao gio de doc mang sha moi ma
        thieu chunks (re-ingest sau do se skip va doc bien mat khoi search).
        """
        check_embedding_dim(embedding_dim)
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            if existing_doc_id is None:
                cur.execute(
                    "INSERT INTO rag_documents (env, title, version, doc_type, visibility, "
                    "allowed_roles, source_uri, content_sha256, embedding_model, embedding_dim, "
                    "effective_date) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING doc_id",
                    (
                        env,
                        meta.title,
                        meta.version,
                        meta.doc_type,
                        meta.visibility,
                        list(meta.allowed_roles),
                        meta.source_uri,
                        meta.content_sha256,
                        embedding_model,
                        embedding_dim,
                        meta.effective_date,
                    ),
                )
                row = cur.fetchone()
                doc_id = str(row[0]) if row else ""
            else:
                doc_id = existing_doc_id
                cur.execute(
                    "UPDATE rag_documents SET title=%s, version=%s, doc_type=%s, visibility=%s, "
                    "allowed_roles=%s, source_uri=%s, content_sha256=%s, effective_date=%s, "
                    "embedding_model=%s, embedding_dim=%s WHERE doc_id=%s",
                    (
                        meta.title,
                        meta.version,
                        meta.doc_type,
                        meta.visibility,
                        list(meta.allowed_roles),
                        meta.source_uri,
                        meta.content_sha256,
                        meta.effective_date,
                        embedding_model,
                        embedding_dim,
                        doc_id,
                    ),
                )
                cur.execute("DELETE FROM rag_chunks WHERE doc_id=%s", (doc_id,))
            for c in chunks:
                cur.execute(
                    "INSERT INTO rag_chunks (doc_id, env, chunk_index, section_title, "
                    "page_number, content, embedding, metadata) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s::vector,%s)",
                    (
                        doc_id,
                        env,
                        c.chunk_index,
                        c.section_title,
                        c.page_number,
                        c.content,
                        _vec_literal(c.embedding),
                        json.dumps(c.metadata),
                    ),
                )
        return doc_id

    def list_documents(self, env: str) -> list[RagDocRecord]:
        with psycopg.connect(self._conninfo) as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"SELECT {_DOC_COLS} FROM rag_documents WHERE env = %s ORDER BY created_at",  # noqa: S608 - _DOC_COLS la hang cung
                (env,),
            )
            return [self._to_doc(r) for r in cur.fetchall()]

    def count_chunks(self, env: str) -> int:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM rag_chunks WHERE env = %s", (env,))
            row = cur.fetchone()
        return int(row[0]) if row else 0

    # ---------- chunks ----------

    def delete_chunks(self, doc_id: str) -> int:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM rag_chunks WHERE doc_id = %s", (doc_id,))
            return cur.rowcount

    def insert_chunk(
        self,
        doc_id: str,
        env: str,
        *,
        chunk_index: int,
        section_title: str | None,
        page_number: int | None,
        content: str,
        embedding: list[float],
        metadata: dict[str, Any] | None = None,
    ) -> str:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO rag_chunks (doc_id, env, chunk_index, section_title, "
                "page_number, content, embedding, metadata) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s::vector,%s) RETURNING chunk_id",
                (
                    doc_id,
                    env,
                    chunk_index,
                    section_title,
                    page_number,
                    content,
                    _vec_literal(embedding),
                    json.dumps(metadata or {}),
                ),
            )
            row = cur.fetchone()
        return str(row[0]) if row else ""

    def list_chunks(self, doc_id: str) -> list[ChunkRow]:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT chunk_id::text, content FROM rag_chunks WHERE doc_id = %s ORDER BY chunk_index",
                (doc_id,),
            )
            return [ChunkRow(chunk_id=r[0], content=r[1]) for r in cur.fetchall()]

    def update_chunk_embedding(self, chunk_id: str, embedding: list[float]) -> None:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE rag_chunks SET embedding = %s::vector WHERE chunk_id = %s",
                (_vec_literal(embedding), chunk_id),
            )

    # ---------- retrieval ----------

    def search_vector(
        self,
        *,
        query_vector: list[float],
        caller_env: str,
        caller_roles: list[str],
        top_k: int,
        max_distance: float,
        doc_types: list[str] | None = None,
    ) -> list[RetrievedChunk]:
        params = {
            "query_vec": _vec_literal(query_vector),
            "caller_env": caller_env,
            "caller_roles": caller_roles,
            "top_k": top_k,
            "max_distance": max_distance,
            "doc_types": doc_types,
        }
        with psycopg.connect(self._conninfo) as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(VECTOR_SQL, params)
            rows = cur.fetchall()
        return [RetrievedChunk.from_row(r, float(r["score"]), similarity=float(r["score"])) for r in rows]

    def search_fts(
        self,
        *,
        query: str,
        caller_env: str,
        caller_roles: list[str],
        top_k: int,
        doc_types: list[str] | None = None,
    ) -> list[RetrievedChunk]:
        params = {
            "query": query,
            "caller_env": caller_env,
            "caller_roles": caller_roles,
            "top_k": top_k,
            "doc_types": doc_types,
        }
        with psycopg.connect(self._conninfo) as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(FTS_SQL, params)
            rows = cur.fetchall()
        return [RetrievedChunk.from_row(r, float(r["score"]), similarity=0.0) for r in rows]


_AUDIT_COLS = (
    "audit_id, trace_id, timestamp_utc, env, caller_id, caller_role, tool_name, "
    "tool_tier, input_sha256, sanitized_args, policy_decision, deny_reason, "
    "odoo_model, odoo_record_id, citations_used, egress_provider, latency_ms, "
    "status, error_code"
)


def _jsonable_row(row: dict[str, Any]) -> dict[str, Any]:
    """Row audit_logs -> JSON-safe (datetime -> ISO string)."""
    for k, v in row.items():
        if isinstance(v, datetime):
            row[k] = v.isoformat()
    return row


class PostgresAuditReader:
    """Doc `audit_logs` cho Admin Console (SELECT only)."""

    def __init__(self, conninfo: str) -> None:
        self._conninfo = conninfo

    @staticmethod
    def _where(filters: AuditListFilters) -> tuple[str, list[Any]]:
        clauses = ["env = %s", "timestamp_utc >= %s", "timestamp_utc <= %s"]
        params: list[Any] = [filters.env, filters.ts_from, filters.ts_to]
        if filters.decision:
            clauses.append("policy_decision = %s")
            params.append(filters.decision)
        if filters.tool_name:
            clauses.append("tool_name = %s")
            params.append(filters.tool_name)
        if filters.caller_role:
            clauses.append("caller_role = %s")
            params.append(filters.caller_role)
        if filters.search:
            clauses.append("(trace_id ILIKE %s OR caller_id ILIKE %s)")
            params += [f"%{filters.search}%", f"%{filters.search}%"]
        return " AND ".join(clauses), params

    def list_entries(self, filters: AuditListFilters) -> tuple[list[dict[str, Any]], int]:
        where, params = self._where(filters)
        with psycopg.connect(self._conninfo) as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(f"SELECT count(*) AS n FROM audit_logs WHERE {where}", params)  # noqa: S608 - where tu param co dinh
            total = int(cur.fetchone()["n"])  # type: ignore[index]
            cur.execute(
                f"SELECT {_AUDIT_COLS} FROM audit_logs WHERE {where} "  # noqa: S608
                "ORDER BY timestamp_utc DESC, audit_id DESC LIMIT %s OFFSET %s",
                [*params, filters.limit, filters.offset],
            )
            rows = [_jsonable_row(dict(r)) for r in cur.fetchall()]
        return rows, total

    def decision_counts(self, filters: AuditListFilters) -> dict[str, int]:
        base = AuditListFilters(
            env=filters.env,
            ts_from=filters.ts_from,
            ts_to=filters.ts_to,
            tool_name=filters.tool_name,
            caller_role=filters.caller_role,
            search=filters.search,
        )
        where, params = self._where(base)
        with psycopg.connect(self._conninfo) as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"SELECT policy_decision, count(*) AS n FROM audit_logs "  # noqa: S608
                f"WHERE {where} GROUP BY policy_decision",
                params,
            )
            return {r["policy_decision"]: int(r["n"]) for r in cur.fetchall()}

    def stats_24h(self, env: str, since: Any) -> dict[str, int]:
        with psycopg.connect(self._conninfo) as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT policy_decision, count(*) AS n FROM audit_logs "
                "WHERE env = %s AND timestamp_utc >= %s GROUP BY policy_decision",
                (env, since),
            )
            return {r["policy_decision"]: int(r["n"]) for r in cur.fetchall()}

    def hourly_series(self, env: str, since: Any) -> list[dict[str, Any]]:
        with psycopg.connect(self._conninfo) as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT date_trunc('hour', timestamp_utc) AS hr, "
                "count(*) FILTER (WHERE policy_decision = 'ALLOW') AS allow, "
                "count(*) FILTER (WHERE policy_decision <> 'ALLOW') AS blocked "
                "FROM audit_logs WHERE env = %s AND timestamp_utc >= %s "
                "GROUP BY hr ORDER BY hr",
                (env, since),
            )
            return [
                {"hour": r["hr"], "allow": int(r["allow"]), "blocked": int(r["blocked"])}
                for r in cur.fetchall()
            ]


class PostgresEgressConfigStore:
    """Doc/ghi `admin_egress_config` (migration 0003) - 1 row/env."""

    def __init__(self, conninfo: str) -> None:
        self._conninfo = conninfo

    def get(self, env: str) -> EgressConfigRecord | None:
        from odoo_governed.admin.stores import EgressConfigRecord

        with psycopg.connect(self._conninfo) as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT env, data_egress_policy, extractor_model, openrouter_key_enc, "
                "openrouter_key_masked, openrouter_key_updated_at, updated_by, updated_at "
                "FROM admin_egress_config WHERE env = %s",
                (env,),
            )
            r = cur.fetchone()
        if r is None:
            return None
        return EgressConfigRecord(
            env=r["env"],
            data_egress_policy=r["data_egress_policy"],
            extractor_model=r["extractor_model"],
            openrouter_key_enc=r["openrouter_key_enc"],
            openrouter_key_masked=r["openrouter_key_masked"],
            openrouter_key_updated_at=r["openrouter_key_updated_at"],
            updated_by=r["updated_by"],
            updated_at=r["updated_at"],
        )

    def put(self, record: EgressConfigRecord) -> None:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO admin_egress_config (env, data_egress_policy, extractor_model, "
                "openrouter_key_enc, openrouter_key_masked, openrouter_key_updated_at, "
                "updated_by, updated_at) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,NOW()) "
                "ON CONFLICT (env) DO UPDATE SET data_egress_policy = EXCLUDED.data_egress_policy, "
                "extractor_model = EXCLUDED.extractor_model, "
                "openrouter_key_enc = EXCLUDED.openrouter_key_enc, "
                "openrouter_key_masked = EXCLUDED.openrouter_key_masked, "
                "openrouter_key_updated_at = EXCLUDED.openrouter_key_updated_at, "
                "updated_by = EXCLUDED.updated_by, updated_at = NOW()",
                (
                    record.env,
                    record.data_egress_policy,
                    record.extractor_model,
                    record.openrouter_key_enc,
                    record.openrouter_key_masked,
                    record.openrouter_key_updated_at,
                    record.updated_by,
                ),
            )


class PostgresUserCredentialStore:
    """Doc/ghi `user_odoo_credentials` (migration 0004) - write-only key."""

    _COLS = (
        "scoped_key_id::text, env, odoo_login, odoo_uid, odoo_api_key_enc, "
        "odoo_key_masked, expires_at, created_at, rotated_at"
    )

    def __init__(self, conninfo: str) -> None:
        self._conninfo = conninfo

    @staticmethod
    def _to_record(r: Any) -> Any:
        from odoo_governed.auth.odoo_credentials import UserOdooCredential

        return UserOdooCredential(
            scoped_key_id=r[0],
            env=r[1],
            odoo_login=r[2],
            odoo_uid=int(r[3]),
            api_key_enc=r[4],
            api_key_masked=r[5],
            expires_at=r[6],
            created_at=r[7],
            rotated_at=r[8],
        )

    def get(self, scoped_key_id: str, env: str) -> Any:
        try:
            UUID(scoped_key_id)
        except ValueError:
            return None
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {self._COLS} FROM user_odoo_credentials "  # noqa: S608 - hang cung
                "WHERE scoped_key_id = %s AND env = %s",
                (scoped_key_id, env),
            )
            r = cur.fetchone()
        return self._to_record(r) if r else None

    def put(self, record: Any) -> None:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO user_odoo_credentials (scoped_key_id, env, odoo_login, odoo_uid, "
                "odoo_api_key_enc, odoo_key_masked, expires_at, rotated_at) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT (scoped_key_id) DO UPDATE SET env = EXCLUDED.env, "
                "odoo_login = EXCLUDED.odoo_login, odoo_uid = EXCLUDED.odoo_uid, "
                "odoo_api_key_enc = EXCLUDED.odoo_api_key_enc, "
                "odoo_key_masked = EXCLUDED.odoo_key_masked, "
                "expires_at = EXCLUDED.expires_at, rotated_at = NOW()",
                (
                    record.scoped_key_id,
                    record.env,
                    record.odoo_login,
                    record.odoo_uid,
                    record.api_key_enc,
                    record.api_key_masked,
                    record.expires_at,
                    record.rotated_at,
                ),
            )

    def delete(self, scoped_key_id: str, env: str) -> bool:
        try:
            UUID(scoped_key_id)
        except ValueError:
            return False
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "DELETE FROM user_odoo_credentials WHERE scoped_key_id = %s AND env = %s",
                (scoped_key_id, env),
            )
            return cur.rowcount == 1

    def list(self, env: str) -> list[Any]:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {self._COLS} FROM user_odoo_credentials "  # noqa: S608 - hang cung
                "WHERE env = %s ORDER BY created_at",
                (env,),
            )
            return [self._to_record(r) for r in cur.fetchall()]


class PostgresPfTxEmbeddingStore:
    """Store `pf_tx_embeddings` (migration 0005) - RAG giao dich theo user.

    Moi query deu pre-filter `user_id = %s AND env = %s` o SQL - user A
    khong doc duoc embedding cua user B du phia goi sai.
    """

    def __init__(self, conninfo: str) -> None:
        self._conninfo = conninfo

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
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO pf_tx_embeddings (env, user_id, tx_id, tx_date, content, "
                "embedding, metadata, updated_at) "
                "VALUES (%s,%s,%s,NULLIF(%s,'')::date,%s,%s::vector,%s,NOW()) "
                "ON CONFLICT (env, user_id, tx_id) DO UPDATE SET tx_date = EXCLUDED.tx_date, "
                "content = EXCLUDED.content, embedding = EXCLUDED.embedding, "
                "metadata = EXCLUDED.metadata, updated_at = NOW()",
                (env, UUID(user_id), tx_id, tx_date, content, _vec_literal(embedding), json.dumps(metadata)),
            )

    def search(
        self,
        *,
        env: str,
        user_id: str,
        query_vector: list[float],
        top_k: int,
        max_distance: float,
    ) -> list[Any]:
        from odoo_governed.agent.rag import PfTxHit
        from odoo_governed.rag.odoo_live import odoo_citation

        with psycopg.connect(self._conninfo) as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT tx_id, tx_date::text AS tx_date, content, metadata, "
                "embedding <=> %s::vector AS distance "
                "FROM pf_tx_embeddings WHERE env = %s AND user_id = %s "
                "AND embedding <=> %s::vector <= %s "
                "ORDER BY distance ASC LIMIT %s",
                (
                    _vec_literal(query_vector),
                    env,
                    UUID(user_id),
                    _vec_literal(query_vector),
                    max_distance,
                    top_k,
                ),
            )
            rows = cur.fetchall()
        hits: list[Any] = []
        for r in rows:
            meta = dict(r["metadata"] or {})
            hits.append(
                PfTxHit(
                    tx_id=int(r["tx_id"]),
                    content=str(r["content"]),
                    score=1.0 - float(r["distance"]),
                    citations=(
                        odoo_citation("pf.transaction", int(r["tx_id"]), str(meta.get("note") or "")),
                    ),
                    metadata=meta,
                )
            )
        return hits

    def count(self, *, env: str, user_id: str) -> int:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM pf_tx_embeddings WHERE env = %s AND user_id = %s",
                (env, UUID(user_id)),
            )
            row = cur.fetchone()
            return int(row[0]) if row else 0


class PostgresChatThreadStore:
    """Store `chat_threads` (migration 0005) - ownership thread <-> scoped key."""

    def __init__(self, conninfo: str) -> None:
        self._conninfo = conninfo

    def ensure(self, *, env: str, thread_id: str, scoped_key_id: str) -> None:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO chat_threads (thread_id, env, scoped_key_id) "
                "VALUES (%s,%s,%s) ON CONFLICT (thread_id) DO NOTHING",
                (thread_id, env, UUID(scoped_key_id)),
            )

    def owner_of(self, env: str, thread_id: str) -> str | None:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT scoped_key_id::text FROM chat_threads WHERE env = %s AND thread_id = %s",
                (env, thread_id),
            )
            r = cur.fetchone()
        return r[0] if r else None

    def touch(self, env: str, thread_id: str, *, title: str | None = None) -> None:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE chat_threads SET updated_at = NOW(), "
                "title = COALESCE(%s, title) WHERE env = %s AND thread_id = %s",
                (title, env, thread_id),
            )

    def list_threads(self, env: str, scoped_key_id: str) -> list[Any]:
        from odoo_governed.agent.service import ChatThreadRecord

        with psycopg.connect(self._conninfo) as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT thread_id, env, scoped_key_id::text AS scoped_key_id, title, "
                "created_at, updated_at FROM chat_threads "
                "WHERE env = %s AND scoped_key_id = %s ORDER BY updated_at DESC",
                (env, UUID(scoped_key_id)),
            )
            return [ChatThreadRecord(**r) for r in cur.fetchall()]


class PostgresChatSessionStore:
    """Store `chat_sessions` (migration 0005) - phien chat + CSRF."""

    _COLS = (
        "token_sha256, env, scoped_key_id::text AS scoped_key_id, caller_id, "
        "scoped_key_enc, csrf, expires_at, created_at"
    )

    def __init__(self, conninfo: str) -> None:
        self._conninfo = conninfo

    def create(self, record: Any) -> None:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO chat_sessions (token_sha256, env, scoped_key_id, caller_id, "
                "scoped_key_enc, csrf, expires_at, created_at, last_seen_at) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,NOW())",
                (
                    record.token_sha256,
                    record.env,
                    UUID(record.scoped_key_id),
                    record.caller_id,
                    record.scoped_key_enc,
                    record.csrf,
                    record.expires_at,
                    record.created_at,
                ),
            )

    def get(self, token_sha256: str) -> Any:
        from odoo_governed.agent.sessions import ChatSessionRecord

        with psycopg.connect(self._conninfo) as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"SELECT {self._COLS} FROM chat_sessions WHERE token_sha256 = %s",  # noqa: S608 - hang cung
                (token_sha256,),
            )
            r = cur.fetchone()
        return ChatSessionRecord(**r) if r else None

    def touch(self, token_sha256: str) -> None:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE chat_sessions SET last_seen_at = NOW() WHERE token_sha256 = %s",
                (token_sha256,),
            )

    def delete(self, token_sha256: str) -> None:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM chat_sessions WHERE token_sha256 = %s", (token_sha256,))

    def sweep_expired(self, now: datetime) -> int:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM chat_sessions WHERE expires_at <= %s", (now,))
            return int(cur.rowcount)


class PostgresPfIdempotencyStore:
    """Store `pf_write_idempotency` (migration 0006) - dedupe lenh ghi pf_*.

    Claim-first: `claim()` INSERT hang pending (result NULL) bang ON CONFLICT
    DO NOTHING - Postgres cho insert thu hai toi khi insert thu nhat commit,
    nen dung mot ben gianh duoc key. Ben do ghi that roi `complete()` UPDATE
    result. Ben thua doc lai: result non-NULL -> replay, NULL -> dang xu ly.
    """

    def __init__(self, conninfo: str) -> None:
        self._conninfo = conninfo

    def claim(self, env: str, scope: str, tool_name: str, key: str) -> PfWriteClaim:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO pf_write_idempotency (env, scope, tool_name, idem_key) "
                "VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                (env, scope, tool_name, key),
            )
            if cur.rowcount:
                return PfWriteClaim("claimed")
            cur.execute(
                "SELECT result FROM pf_write_idempotency "
                "WHERE env = %s AND scope = %s AND tool_name = %s AND idem_key = %s",
                (env, scope, tool_name, key),
            )
            r = cur.fetchone()
        result = dict(r[0]) if r and r[0] is not None else None
        return PfWriteClaim("pending") if result is None else PfWriteClaim("replay", result)

    def complete(self, env: str, scope: str, tool_name: str, key: str, result: Any) -> None:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE pf_write_idempotency SET result = %s "
                "WHERE env = %s AND scope = %s AND tool_name = %s AND idem_key = %s",
                (json.dumps(result, default=str), env, scope, tool_name, key),
            )

    def get(self, env: str, scope: str, tool_name: str, key: str) -> Any:
        with psycopg.connect(self._conninfo) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT result FROM pf_write_idempotency "
                "WHERE env = %s AND scope = %s AND tool_name = %s AND idem_key = %s",
                (env, scope, tool_name, key),
            )
            r = cur.fetchone()
        return dict(r[0]) if r and r[0] is not None else None
