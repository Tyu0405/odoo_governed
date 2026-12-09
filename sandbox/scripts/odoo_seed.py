"""odoo-gov demo seed - chay BEN TRONG `odoo shell` (superuser).

Ghi seed_data len Odoo sandbox: marker env, service user + API key,
partners, products + ton kho. Idempotent. In ra cac dong GOV_* de CLI parse.
"""

exec(open("/mnt/sandbox/scripts/seed_lib.py", encoding="utf-8").read())

ensure_marker()
svc = ensure_svc_user()
keys_revoked = revoke_svc_api_keys(svc)
key = gen_api_key(svc)
journal_id = ensure_accounting()
p_created, p_updated = upsert_partners()
pr_created, pr_updated = upsert_products()

# odoo shell khong tu commit khi thoat - phai commit tuong minh.
env.cr.commit()

print("GOV_SVC_APIKEY=" + key)
print(
    "GOV_RESULT "
    + json.dumps(
        {
            "svc_uid": svc.id,
            "keys_revoked": keys_revoked,
            "journal_id": journal_id,
            "partners_created": p_created,
            "partners_updated": p_updated,
            "products_created": pr_created,
            "products_updated": pr_updated,
        }
    )
)
