"""Postgres stores dung psycopg 3. Moi store map dung schema trong migrations/."""

from __future__ import annotations

import json
from typing import Any

import psycopg
from psycopg.rows import dict_row

from odoo_governed.audit.logger import AuditEntry
from odoo_governed.auth.keys import ApiKeyRecord
from odoo_governed.errors import ErrorCode, GovernedError
from odoo_governed.policy.killswitch import FlagState
from odoo_governed.rag.retrieval import FTS_SQL, VECTOR_SQL, RetrievedChunk
from odoo_governed.rag.store import ChunkInsert, ChunkRow, RagDocMeta, RagDocRecord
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
