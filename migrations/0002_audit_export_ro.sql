-- 0002_audit_export_ro.sql - Role chi-SELECT cho `odoo-gov audit export`
-- Doc audit_logs bang tai khoan least-privilege; KHONG INSERT/UPDATE/DELETE.
--
-- Role tao o che do NOLOGIN: khong co password mac dinh nao trong repo.
-- Operator tu cap quyen truy cap khi deploy, 1 trong 2 cach:
--   ALTER ROLE mcp_audit_ro LOGIN PASSWORD '<bi-mat>';   -- login truc tiep
--   GRANT mcp_audit_ro TO <user_doc>;                    -- hoac ke thua quyen
-- TODO(HOANGDN-227): job xoa du lieu hot > 365 ngay se dung role rieng.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mcp_audit_ro') THEN
        CREATE ROLE mcp_audit_ro NOLOGIN;
    END IF;
END
$$;

GRANT SELECT ON audit_logs TO mcp_audit_ro;
