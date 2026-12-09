{
    "name": "Governed Service Access",
    "version": "19.0.1.0.0",
    "category": "Technical",
    "summary": "Least-privilege ACL + record rules for the odoo_governed service user",
    "description": """
Governed Service Access
=======================

Lop bao mat least-privilege (SRS 7.1) cho tai khoan dich vu ``svc_odoo_governed``
duoc Governed MCP Server dung qua JSON-2 API:

- Chi DOC cac model trong read allowlist (partner, product, stock, invoice...).
- CHI TAO NHAP: account.move (in_invoice), sale.order (draft), crm.lead (tag
  ``ai-draft``), ir.attachment, mail.message (note noi bo, partner_ids=[]).
- Khong quyen unlink tren moi model.
- Marker ``ir.config_parameter`` ``governed.env`` cho env handshake (FR-ENV-01).

Luu y: record rule khong the chan chuyen trang thai (action_post/confirm) -
rang buoc do duoc thi hanh o tang tool/allowlist cua MCP Server.
""",
    "depends": [
        "mail",
        "contacts",
        "account",
        "crm",
        "sale_management",
        "stock",
        "purchase",
    ],
    "data": [
        "security/governed_groups.xml",
        "security/ir.model.access.csv",
        "security/governed_rules.xml",
        "security/governed_rules_readonly.xml",
        "data/governed_data.xml",
    ],
    "installable": True,
    "application": False,
    "license": "LGPL-3",
}
