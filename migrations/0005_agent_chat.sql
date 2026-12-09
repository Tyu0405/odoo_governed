-- 0005_agent_chat.sql - P4-2: agent LangGraph so thu chi + trang chat
--
-- * pf_tx_embeddings: embedding giao dich theo USER (cot user_id = scoped
--   key_id) - RAG lich su giao dich, SQL pre-filter user_id+env o tang store.
-- * chat_threads: quan he thread_id <-> scoped_key_id (ownership; thread_id
--   dang 'u:<key_id>:<slug>').
-- * chat_sessions: phien trang chat (cookie opaque, CSRF, scoped key ma hoa
--   AES-256-GCM gcm1.<b64> - KHONG plaintext).
-- * Bang checkpoints/checkpoint_blobs/checkpoint_writes/checkpoint_migrations
--   do langgraph PostgresSaver.setup() tao (idempotent) khi migrate/serve;
--   grants cho mcp_app_role chay trong ensure_checkpointer_grants()
--   (db/migrate.py) ngay sau setup.

CREATE TABLE IF NOT EXISTS pf_tx_embeddings (
    id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    env          TEXT NOT NULL CHECK (env IN ('prod', 'sandbox')),
    user_id      UUID NOT NULL REFERENCES api_keys(key_id) ON DELETE CASCADE,
    tx_id        BIGINT NOT NULL,
    tx_date      DATE,
    content      TEXT NOT NULL,
    content_tsv  TSVECTOR GENERATED ALWAYS AS (to_tsvector('simple', content)) STORED,
    embedding    VECTOR(1024) NOT NULL,
    metadata     JSONB NOT NULL DEFAULT '{}',
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (env, user_id, tx_id)
);
CREATE INDEX IF NOT EXISTS idx_pf_tx_embeddings_hnsw
    ON pf_tx_embeddings USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS idx_pf_tx_embeddings_fts
    ON pf_tx_embeddings USING gin (content_tsv);

CREATE TABLE IF NOT EXISTS chat_threads (
    thread_id     TEXT PRIMARY KEY,
    env           TEXT NOT NULL CHECK (env IN ('prod', 'sandbox')),
    scoped_key_id UUID NOT NULL REFERENCES api_keys(key_id) ON DELETE CASCADE,
    title         TEXT NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_chat_threads_user
    ON chat_threads (env, scoped_key_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS chat_sessions (
    token_sha256   TEXT PRIMARY KEY,          -- sha256(token cookie), khong luu token
    env            TEXT NOT NULL CHECK (env IN ('prod', 'sandbox')),
    scoped_key_id  UUID NOT NULL REFERENCES api_keys(key_id) ON DELETE CASCADE,
    caller_id      TEXT NOT NULL,
    scoped_key_enc TEXT NOT NULL,             -- gcm1.<b64>, KHONG plaintext
    csrf           TEXT NOT NULL,
    expires_at     TIMESTAMPTZ NOT NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_chat_sessions_expiry ON chat_sessions (expires_at);

GRANT SELECT, INSERT, UPDATE, DELETE ON pf_tx_embeddings TO mcp_app_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON chat_threads TO mcp_app_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON chat_sessions TO mcp_app_role;
