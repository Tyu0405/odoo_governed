-- 0004_user_odoo_credentials.sql - Map scoped key -> credential Odoo per-user
-- (profile odoo_nh, addon Sổ thu chi cá nhân). API key Odoo luu ma hoa
-- AES-256-GCM (token gcm1.<b64>), write-only: API chi tra masked.

CREATE TABLE IF NOT EXISTS user_odoo_credentials (
    scoped_key_id    UUID PRIMARY KEY REFERENCES api_keys(key_id) ON DELETE CASCADE,
    env              TEXT NOT NULL CHECK (env IN ('prod', 'sandbox')),
    odoo_login       TEXT NOT NULL,
    odoo_uid         BIGINT NOT NULL,
    odoo_api_key_enc TEXT NOT NULL,        -- gcm1.<b64>, KHONG plaintext
    odoo_key_masked  TEXT NOT NULL,        -- 'xxxx...yyyy' hien thi read-only
    expires_at       TIMESTAMPTZ NOT NULL, -- key Odoo khong co han -> tu choi gan
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    rotated_at       TIMESTAMPTZ           -- lan xoay key gan nhat (NULL = chua xoay)
);

GRANT SELECT, INSERT, UPDATE, DELETE ON user_odoo_credentials TO mcp_app_role;

-- Mo rong role scoped key: `personal_finance` cho user cuoi dung tool pf_*.
ALTER TABLE api_keys DROP CONSTRAINT IF EXISTS api_keys_caller_role_check;
ALTER TABLE api_keys ADD CONSTRAINT api_keys_caller_role_check
    CHECK (caller_role IN ('admin', 'finance', 'sales', 'auditor', 'personal_finance'));
