{
    "name": "Governed Admin Console",
    "version": "19.0.1.0.0",
    "category": "Technical",
    "summary": "Admin Console cua odoo_governed chay ben trong Odoo (HOANGDN-229)",
    "description": """
Governed Admin Console
======================

App Odoo thay cho Admin Console web cua odoo_governed:

- Overview & Kill Switch 3 muc (GLOBAL_READ_ONLY / TOOL_DISABLE / FULL_SHUTDOWN,
  reason bat buoc).
- Audit Log Viewer: loc, xem chi tiet, export Cold Archive.
- Scoped MCP API Keys (plaintext hien dung 1 lan) + Odoo Key Map
  (user_odoo_credentials: gan/thu hoi, chi masked, expires_at bat buoc).
- AI Extractor & Egress Policy: DATA_EGRESS_POLICY, EXTRACTOR_MODEL,
  OpenRouter key write-only, test ZDR.

Trinh duyet chi goi controller JSON-RPC noi bo cua Odoo (auth='user', group
``Governed Admin`` bat buoc). Backend addon goi server-to-server toi
``/admin/api/*`` cua odoo_governed voi ``Authorization: Bearer <ADMIN_API_KEY>``
+ ``X-Governed-Actor: <login>``. Key khong bao gio xuong trinh duyet hay vao
log. Cau hinh qua ``ir.config_parameter`` hoac bien moi truong:

- ``governed_admin.base_url`` / env ``GOVERNED_ADMIN_BASE_URL`` (mac dinh
  ``http://mcp:8000`` theo deploy/compose.sandbox.yml).
- ``governed_admin.api_key`` / env ``GOVERNED_ADMIN_API_KEY`` (khuyen nghi env:
  ir.config_parameter doc duoc boi internal user).
""",
    "depends": ["web"],
    "data": [
        "security/governed_admin_security.xml",
        "security/ir.model.access.csv",
        "views/governed_admin_menus.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "governed_admin/static/src/**/*.js",
            "governed_admin/static/src/**/*.xml",
            "governed_admin/static/src/**/*.scss",
        ],
    },
    "installable": True,
    "application": True,
    "license": "LGPL-3",
}
