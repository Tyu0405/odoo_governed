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

Lop chan 2 tang: ACL/record rule (quyen ghi) + Python guard
``models/governed_guard.py`` chan cung moi method chuyen trang thai
(action_post/confirm/cancel/payment/gui email tren move/order,
set_won/set_lost/stage won tren crm.lead) va moi duong set ``state``
khac ``draft`` cho tai khoan svc (record rule don thuan khong chan duoc
method chuyen trang thai - SRS 4.3, 7.1). Guard bo qua ``env.su`` vi do la
code noi bo Odoo chay trong luong svc, khong phai call JSON-2 cua svc.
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
