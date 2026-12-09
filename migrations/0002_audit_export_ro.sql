-- 0002_audit_export_ro.sql - Role chi-SELECT cho `odoo-gov audit export`
-- Doc audit_logs bang tai khoan least-privilege; KHONG INSERT/UPDATE/DELETE.
-- TODO(HOANGDN-227): job xoa du lieu hot > 365 ngay se dung role rieng.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mcp_audit_ro') THEN
        CREATE ROLE mcp_audit_ro LOGIN PASSWORD 'change-me-in-env';
    END IF;
END
$$;

GRANT SELECT ON audit_logs TO mcp_audit_ro;
