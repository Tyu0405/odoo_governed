-- Idempotency cho lenh ghi pf_* (P4-2): replay cung key tra ket qua cu.
CREATE TABLE IF NOT EXISTS pf_write_idempotency (
    env TEXT NOT NULL,
    scope TEXT NOT NULL,        -- scoped_key_id (co lap theo user)
    tool_name TEXT NOT NULL,    -- pf_add_transaction | pf_set_budget
    idem_key TEXT NOT NULL,     -- confirm_id cua luot HITL
    result JSONB NOT NULL,      -- data handler tra ve lan ghi dau
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (env, scope, tool_name, idem_key)
);
