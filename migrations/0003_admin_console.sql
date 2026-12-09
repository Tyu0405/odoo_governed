-- 0003_admin_console.sql - Cau hinh Admin Console (egress + key ma hoa)
-- Quyen toi thieu: mcp_app_role chi SELECT/INSERT/UPDATE dung bang nay.

CREATE TABLE IF NOT EXISTS admin_egress_config (
    env                      TEXT PRIMARY KEY CHECK (env IN ('prod', 'sandbox')),
    data_egress_policy       TEXT NOT NULL CHECK (data_egress_policy IN ('local_only', 'cloud_zdr')),
    extractor_model          TEXT NOT NULL DEFAULT '',
    openrouter_key_enc       TEXT,        -- token gcm1.<b64> AES-256-GCM, KHONG plaintext
    openrouter_key_masked    TEXT,        -- 'sk-or-...xxxx' hien thi read-only
    openrouter_key_updated_at TIMESTAMPTZ,
    updated_by               TEXT NOT NULL,
    updated_at               TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

GRANT SELECT, INSERT, UPDATE ON admin_egress_config TO mcp_app_role;
