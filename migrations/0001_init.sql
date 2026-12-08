-- 0001_init.sql - Schema service PG (pgvector + audit + governance)
-- Chay tren DB service rieng (odoo_gov_prod / odoo_gov_sandbox),
-- TUYET DOI khong cai vao database Odoo chinh.

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ---------- 6.1 RAG ----------

CREATE TABLE IF NOT EXISTS rag_documents (
    doc_id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    env              TEXT NOT NULL CHECK (env IN ('prod', 'sandbox')),
    title            TEXT NOT NULL,
    version          TEXT NOT NULL DEFAULT '1.0',
    doc_type         TEXT NOT NULL CHECK (doc_type IN ('sop', 'policy', 'contract', 'catalog', 'invoice_archive')),
    visibility       TEXT NOT NULL CHECK (visibility IN ('public', 'restricted')),
    allowed_roles    TEXT[] NOT NULL DEFAULT '{}',
    source_uri       TEXT NOT NULL,
    content_sha256   TEXT NOT NULL,
    embedding_model  TEXT NOT NULL,
    embedding_dim    INT NOT NULL,
    effective_date   DATE,
    is_active        BOOLEAN NOT NULL DEFAULT TRUE,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (env, content_sha256, version)
);

CREATE TABLE IF NOT EXISTS rag_chunks (
    chunk_id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    doc_id           UUID NOT NULL REFERENCES rag_documents(doc_id) ON DELETE CASCADE,
    env              TEXT NOT NULL CHECK (env IN ('prod', 'sandbox')),
    chunk_index      INT NOT NULL,
    section_title    TEXT,
    page_number      INT,
    content          TEXT NOT NULL,
    content_tsv      TSVECTOR GENERATED ALWAYS AS (to_tsvector('simple', content)) STORED,
    embedding        VECTOR(1024) NOT NULL, -- theo embedding_dim co dinh cua moi truong
    metadata         JSONB NOT NULL DEFAULT '{}',
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_rag_chunks_hnsw ON rag_chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS idx_rag_chunks_tsv  ON rag_chunks USING gin (content_tsv);
CREATE INDEX IF NOT EXISTS idx_rag_docs_acl    ON rag_documents USING gin (allowed_roles);

-- ---------- 6.2 ingestion_jobs ----------

CREATE TABLE IF NOT EXISTS ingestion_jobs (
    job_id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    env                 TEXT NOT NULL CHECK (env IN ('prod', 'sandbox')),
    idempotency_key     TEXT NOT NULL,
    doc_kind            TEXT NOT NULL CHECK (doc_kind IN ('vendor_bill', 'crm_rfq')),
    source_channel      TEXT NOT NULL,
    source_filename     TEXT,
    status              TEXT NOT NULL CHECK (status IN ('PROCESSING', 'COMPLETED', 'DUPLICATE_DETECTED', 'NEEDS_TRIAGE', 'FAILED')),
    extracted_payload   JSONB,
    warnings            JSONB NOT NULL DEFAULT '[]',
    odoo_model          TEXT,
    odoo_record_id      BIGINT,
    hitl_status         TEXT NOT NULL DEFAULT 'PENDING_REVIEW' CHECK (hitl_status IN ('PENDING_REVIEW', 'APPROVED_AS_IS', 'APPROVED_WITH_EDITS', 'REJECTED_CANCELLED')),
    hitl_diff           JSONB,
    trace_id            TEXT NOT NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (env, idempotency_key)
);

-- ---------- 6.3 audit_logs (partition theo thang, append-only) ----------

CREATE TABLE IF NOT EXISTS audit_logs (
    audit_id          BIGSERIAL,
    trace_id          TEXT NOT NULL,
    timestamp_utc     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    env               TEXT NOT NULL CHECK (env IN ('prod', 'sandbox')),
    caller_id         TEXT NOT NULL,
    caller_role       TEXT NOT NULL,
    tool_name         TEXT NOT NULL,
    tool_tier         TEXT NOT NULL CHECK (tool_tier IN ('tier0_read', 'tier1_draft', 'admin_control')),
    input_sha256      TEXT NOT NULL,
    sanitized_args    JSONB NOT NULL,
    policy_decision   TEXT NOT NULL CHECK (policy_decision IN ('ALLOW', 'DENY', 'KILL_SWITCH_BLOCKED')),
    deny_reason       TEXT,
    odoo_model        TEXT,
    odoo_record_id    BIGINT,
    citations_used    JSONB NOT NULL DEFAULT '[]',
    egress_provider   TEXT NOT NULL DEFAULT 'local',
    latency_ms        INT NOT NULL,
    status            TEXT NOT NULL CHECK (status IN ('SUCCESS', 'BLOCKED', 'ERROR')),
    error_code        TEXT,
    PRIMARY KEY (audit_id, timestamp_utc)
) PARTITION BY RANGE (timestamp_utc);

-- Partition cho cac thang gan nhat + default; job dinh ky se tao them.
CREATE TABLE IF NOT EXISTS audit_logs_2026_12 PARTITION OF audit_logs
    FOR VALUES FROM ('2026-12-01') TO ('2027-01-01');
CREATE TABLE IF NOT EXISTS audit_logs_2027_01 PARTITION OF audit_logs
    FOR VALUES FROM ('2027-01-01') TO ('2027-02-01');
CREATE TABLE IF NOT EXISTS audit_logs_2027_02 PARTITION OF audit_logs
    FOR VALUES FROM ('2027-02-01') TO ('2027-03-01');
CREATE TABLE IF NOT EXISTS audit_logs_default PARTITION OF audit_logs DEFAULT;

CREATE INDEX IF NOT EXISTS idx_audit_trace ON audit_logs (trace_id);
CREATE INDEX IF NOT EXISTS idx_audit_ts     ON audit_logs (timestamp_utc);

-- ---------- 6.4 control_flags + api_keys ----------

CREATE TABLE IF NOT EXISTS control_flags (
    flag_key       TEXT PRIMARY KEY, -- 'GLOBAL_READ_ONLY', 'FULL_SHUTDOWN', 'TOOL_DISABLE:<tool>'
    env            TEXT NOT NULL CHECK (env IN ('prod', 'sandbox')),
    is_enabled     BOOLEAN NOT NULL DEFAULT FALSE,
    reason         TEXT NOT NULL,
    updated_by     TEXT NOT NULL,
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS api_keys (
    key_id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    env            TEXT NOT NULL CHECK (env IN ('prod', 'sandbox')),
    key_sha256     TEXT NOT NULL UNIQUE,
    caller_id      TEXT NOT NULL,
    caller_role    TEXT NOT NULL CHECK (caller_role IN ('admin', 'finance', 'sales', 'auditor')),
    is_active      BOOLEAN NOT NULL DEFAULT TRUE,
    expires_at     TIMESTAMPTZ,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ---------- Role DB cua app: append-only tren audit_logs ----------

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mcp_app_role') THEN
        CREATE ROLE mcp_app_role LOGIN PASSWORD 'change-me-in-env';
    END IF;
END
$$;

GRANT SELECT, INSERT ON audit_logs TO mcp_app_role;
REVOKE UPDATE, DELETE, TRUNCATE ON audit_logs FROM mcp_app_role;
GRANT SELECT, INSERT, UPDATE ON ingestion_jobs TO mcp_app_role;
GRANT SELECT, INSERT, UPDATE ON control_flags TO mcp_app_role;
GRANT SELECT, INSERT, UPDATE ON api_keys TO mcp_app_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON rag_documents, rag_chunks TO mcp_app_role;
GRANT USAGE ON SEQUENCE audit_logs_audit_id_seq TO mcp_app_role;
