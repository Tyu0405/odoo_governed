"""odoo-gov demo reset - chay BEN TRONG `odoo shell` (superuser).

Xoa ban ghi do svc/AI tao (note, attachment, lead tag ai-draft, order/bill
draft) roi upsert lai seed data - khoi phuc sandbox nhanh (<60s), khong can
reinstall module. Idempotent. In ra cac dong GOV_* de CLI parse.
"""

exec(open("/mnt/sandbox/scripts/seed_lib.py", encoding="utf-8").read())

ensure_marker()
svc = ensure_svc_user()

deleted = {}
# Thu tu: message -> attachment -> lead -> order -> move (draft do svc tao)
msgs = env["mail.message"].search([("create_uid", "=", svc.id)])
msgs.unlink()
deleted["mail.message"] = len(msgs)

atts = env["ir.attachment"].search([("create_uid", "=", svc.id)])
atts.unlink()
deleted["ir.attachment"] = len(atts)

leads = env["crm.lead"].search([("tag_ids", "in", [ai_tag_id()])])
leads.unlink()
deleted["crm.lead"] = len(leads)

orders = env["sale.order"].search([("state", "=", "draft"), ("create_uid", "=", svc.id)])
orders.unlink()
deleted["sale.order"] = len(orders)

moves = env["account.move"].search(
    [
        ("move_type", "=", "in_invoice"),
        ("state", "=", "draft"),
        ("create_uid", "=", svc.id),
    ]
)
moves.unlink()
deleted["account.move"] = len(moves)

p_created, p_updated = upsert_partners()
pr_created, pr_updated = upsert_products()

env.cr.commit()

print(
    "GOV_RESULT "
    + json.dumps(
        {
            "deleted": deleted,
            "partners_created": p_created,
            "partners_updated": p_updated,
            "products_created": pr_created,
            "products_updated": pr_updated,
        }
    )
)
