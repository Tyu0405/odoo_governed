-- Idempotency cho lenh ghi pf_* (P4-2): replay cung key tra ket qua cu.
-- Claim-first: claim() INSERT hang pending (result NULL) gianh key; ben gianh
-- duoc ghi that roi UPDATE result -> ben thua doc lai: replay hoac "dang xu ly".
CREATE TABLE IF NOT EXISTS pf_write_idempotency (
    env TEXT NOT NULL,
    scope TEXT NOT NULL,        -- scoped_key_id (co lap theo user)
    tool_name TEXT NOT NULL,    -- pf_add_transaction | pf_set_budget
    idem_key TEXT NOT NULL,     -- confirm_id cua luot HITL
    result JSONB,               -- NULL = dang xu ly; non-NULL = ket qua lan ghi dau
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (env, scope, tool_name, idem_key)
);

-- Quyen toi thieu: claim=INSERT, doc replay=SELECT, dien ket qua=UPDATE.
GRANT SELECT, INSERT, UPDATE ON pf_write_idempotency TO mcp_app_role;
