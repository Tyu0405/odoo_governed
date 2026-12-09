"""odoo-gov demo seed-pf - chay BEN TRONG `odoo shell` (superuser).

Ghi du lieu gia lap cho addon `hsoft_personal_finance` (So Thu Chi ca nhan):
2 user A/B (group pf), API key co han, vi/danh muc/han muc/giao dich vai
thang - 100% du lieu biu trong seed_data/pf_data.json. Idempotent (xoa +
tao lai giao dich cua 2 user). In ra cac dong GOV_PF_KEY_*/GOV_RESULT de
CLI parse.

Khoa an toan (2 tang, giong odoo_seed):
1. CLI `odoo-gov demo seed-pf` kiem APP_ENV + PROD_LOCK + URL local.
2. ensure_marker() duoi day TU CHOI khi governed.env khong phai 'sandbox'.

Ban ghi pf.* phai duoc tao `with_user(u)` vi model override create() ep
user_id=env.uid; record rule strict-owner cung chan moi truy cap cheo.
"""

exec(open("/mnt/sandbox/scripts/seed_lib.py", encoding="utf-8").read())

PF_MODULE = "hsoft_personal_finance"
PF_GROUP_XMLID = "hsoft_personal_finance.group_personal_finance_user"
PF_KEY_NAME = "odoo-gov-pf"


def _pf_spec():
    spec = _load_json("pf_data.json")
    if not spec or "users" not in spec:
        gov_abort("khong doc duoc pf_data.json trong GOV_DATA_DIR")
    return spec


def _assert_pf_module():
    mod = env["ir.module.module"].search([("name", "=", PF_MODULE)], limit=1)
    if not mod or mod.state != "installed":
        state = mod.state if mod else "missing"
        gov_abort(
            "module %s state=%s - can `odoo -i %s` truoc "
            "(chay `odoo-gov demo seed-pf`)" % (PF_MODULE, state, PF_MODULE)
        )


def ensure_pf_users(uspec):
    """Dam bao 2 user gia lap ton tai + co group pf (idempotent theo login)."""
    Users = env["res.users"]
    grp = env.ref(PF_GROUP_XMLID)
    base_grp = env.ref("base.group_user")
    gfield = "group_ids" if "group_ids" in Users._fields else "groups_id"
    users = {}
    for key, us in uspec.items():
        u = Users.search([("login", "=", us["login"])], limit=1)
        if not u:
            u = Users.create(
                {
                    "login": us["login"],
                    "name": us["name"],
                    "password": "",
                    gfield: [(4, base_grp.id), (4, grp.id)],
                }
            )
        elif grp.id not in getattr(u, gfield).ids:
            u.write({gfield: [(4, grp.id)]})
        users[key] = u
    return users


def _uenv(user, model):
    """env cua model chay DUOI QUYEN user (bat buoc: model ep user_id=uid)."""
    return env[model].with_user(user)


def _upsert(rec, model_env, vals):
    if rec:
        rec.write(vals)
        return rec
    return model_env.create(vals)


def seed_pf_user(user, uspec):
    """Wipe + tao lai toan bo du lieu pf cua 1 user - idempotent."""
    Tx = _uenv(user, "pf.transaction")
    Tx.search([("user_id", "=", user.id)]).unlink()

    wmap = {}
    Wallet = _uenv(user, "pf.wallet")
    for w in uspec["wallets"]:
        rec = Wallet.search([("user_id", "=", user.id), ("name", "=", w["name"])], limit=1)
        wmap[w["ref"]] = _upsert(
            rec,
            Wallet,
            {
                "name": w["name"],
                "sequence": w.get("sequence", 10),
                "icon": w.get("icon", "fa-credit-card"),
                "color": w.get("color", "#2563EB"),
                "initial_balance": w.get("initial_balance", 0),
            },
        )

    cmap = {}
    Category = _uenv(user, "pf.category")
    for c in uspec["categories"]:
        rec = Category.search([("user_id", "=", user.id), ("name", "=", c["name"])], limit=1)
        cmap[c["name"]] = _upsert(
            rec,
            Category,
            {
                "name": c["name"],
                "tx_type": c["tx_type"],
                "sequence": c.get("sequence", 10),
                "icon": c.get("icon", "fa-tag"),
                "color": c.get("color", "#64748B"),
            },
        )

    Budget = _uenv(user, "pf.budget")
    budget = Budget.search([("user_id", "=", user.id)], limit=1)
    _upsert(budget, Budget, {"monthly_limit": uspec["budget_monthly"]})

    for t in uspec["transactions"]:
        vals = {
            "tx_type": t["tx_type"],
            "amount": t["amount"],
            "wallet_id": wmap[t["wallet"]].id,
            "tx_date": t["tx_date"],
            "note": "[%s] %s" % (t["ref"], t.get("note") or ""),
        }
        if t["tx_type"] == "transfer":
            vals["dest_wallet_id"] = wmap[t["dest_wallet"]].id
        else:
            vals["category_id"] = cmap[t["category"]].id
        Tx.create(vals)

    return {
        "uid": user.id,
        "wallets": len(wmap),
        "categories": len(cmap),
        "transactions": len(uspec["transactions"]),
    }


ensure_marker()
spec = _pf_spec()
_assert_pf_module()
users = ensure_pf_users(spec["users"])

keys = {}
for ukey, user in users.items():
    revoke_svc_api_keys(user, PF_KEY_NAME)
    keys[ukey] = gen_api_key(user, PF_KEY_NAME)

result = {ukey: seed_pf_user(user, spec["users"][ukey]) for ukey, user in users.items()}

# odoo shell khong tu commit khi thoat - phai commit tuong minh.
env.cr.commit()

for ukey in sorted(keys):
    print("GOV_PF_KEY_%s=%s" % (ukey, keys[ukey]))
print("GOV_RESULT " + json.dumps(result))
