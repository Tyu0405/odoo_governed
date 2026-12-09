"""Thu vien chung cho seed/reset - chay BEN TRONG `odoo shell` (superuser).

Khong import duoc module ngoai; chi dung `env` co san trong odoo shell
va doc seed data da mount tai GOV_DATA_DIR (env var).
"""

import datetime
import glob
import json
import os

DATA_DIR = os.environ.get("GOV_DATA_DIR", "/mnt/sandbox/seed_data")
SVC_LOGIN = "svc_odoo_governed"
SVC_GROUP_XMLID = "governed_service.group_governed_service"
SVC_USER_XMLID = "governed_service.user_svc_odoo_governed"
AI_TAG_XMLID = "governed_service.tag_ai_draft"


def gov_abort(msg):
    """Thoat ngay voi thong bao GOV_ABORT de CLI parse."""
    print("GOV_ABORT=" + msg)
    raise Exception(msg)


def ensure_marker():
    """Khoa an toan tang 2: tu choi ghi len DB khong phai sandbox.

    Addon khong ship marker - chi ham nay TAO 'sandbox' khi marker vang mat,
    va chi khi CLI truyen co tuong minh GOV_SET_MARKER=1. Marker co gia tri
    khac ('prod', ...) -> abort tuyet doi, khong bao gio ghi de.
    """
    icp = env["ir.config_parameter"]
    marker = icp.get_param("governed.env")
    if marker == "sandbox":
        return "sandbox"
    if marker:
        gov_abort("governed.env=%r - KHONG phai sandbox, tu choi seed" % marker)
    if os.environ.get("GOV_SET_MARKER") != "1":
        gov_abort("governed.env chua dat - can co GOV_SET_MARKER=1 de tao marker sandbox")
    icp.set_param("governed.env", "sandbox")
    return "sandbox"


def ensure_svc_user():
    """Dam bao user dich vu ton tai (addon data xml tao san, day la fallback)."""
    svc = env["res.users"].search([("login", "=", SVC_LOGIN)], limit=1)
    if svc:
        return svc
    grp = env.ref(SVC_GROUP_XMLID)
    return env["res.users"].create(
        {
            "login": SVC_LOGIN,
            "name": "svc_odoo_governed (AI governed service)",
            "password": "",
            "group_ids": [
                (4, env.ref("base.group_user").id),
                (4, grp.id),
            ],
        }
    )


def revoke_svc_api_keys(svc):
    """Thu hoi moi API key 'odoo-gov' cu cua svc truoc khi sinh key moi.

    Moi lan demo seed sinh key moi; key cu con han (<90 ngay) van dang nhap
    duoc -> phai xoa de tranh tich luy credential thua.
    """
    Akm = env["res.users.apikeys"]
    domain = [("user_id", "=", svc.id)]
    if "name" in Akm._fields:
        domain.append(("name", "=", "odoo-gov"))
    keys = Akm.search(domain)
    if keys:
        keys.unlink()
    return len(keys)


def gen_api_key(svc):
    """Sinh API key cho svc qua internal _generate (chay trong shell).

    Odoo 19: res.users.apikeys._generate(scope, name, uid?) - thu nhieu
    chu ky de chiu khac biet phien ban.
    """
    akm = env["res.users.apikeys"].with_user(svc)
    # Odoo 19: API key toi da 90 ngay -> dat 89 ngay.
    expiry = datetime.datetime.now() + datetime.timedelta(days=89)
    attempts = [
        # Odoo 19: _generate(scope, name, expiration_date) tren with_user(svc)
        lambda: akm._generate(None, "odoo-gov", expiry),
        lambda: akm._generate("rpc", "odoo-gov", expiry),
        # Cu hon: _generate(scope, name, uid)
        lambda: akm._generate(None, "odoo-gov", svc.id),
        lambda: akm._generate("rpc", "odoo-gov", svc.id),
        lambda: akm._generate(None, "odoo-gov"),
        lambda: akm._generate("rpc", "odoo-gov"),
    ]
    err = None
    for attempt in attempts:
        try:
            key = attempt()
            if key:
                return key
        except Exception as exc:  # thu chu ky tiep theo
            err = exc
    gov_abort("khong tao duoc API key cho svc: %r" % err)


def _load_json(name):
    files = glob.glob(os.path.join(DATA_DIR, name))
    if not files:
        return []
    with open(files[0], encoding="utf-8") as f:
        return json.load(f)


def upsert_partners():
    """Ghi partners.json len Odoo - idempotent theo vat/name."""
    created = updated = 0
    Partner = env["res.partner"]
    for row in _load_json("partners.json"):
        domain = [["vat", "=", row["vat"]]] if row.get("vat") else [["name", "=", row["name"]]]
        rec = Partner.search(domain, limit=1)
        vals = {
            "name": row["name"],
            "vat": row.get("vat") or False,
            "email": row.get("email") or False,
            "phone": row.get("phone") or False,
            "is_company": bool(row.get("is_company", True)),
            "company_type": "company" if row.get("is_company", True) else "person",
            "customer_rank": 1 if row.get("partner_type") == "customer" else 0,
            "supplier_rank": 1 if row.get("partner_type") == "supplier" else 0,
        }
        if rec:
            rec.write(vals)
            updated += 1
        else:
            Partner.create(vals)
            created += 1
    return created, updated


def upsert_products():
    """Ghi products.json + ton kho - idempotent theo default_code."""
    created = updated = 0
    Template = env["product.template"]
    Uom = env["uom.uom"]
    uom_units = Uom.search([("name", "=", "Units")], limit=1)
    is_storable_field = "is_storable" in Template._fields
    for row in _load_json("products.json"):
        rec = Template.search([("default_code", "=", row["default_code"])], limit=1)
        vals = {
            "name": row["name"],
            "default_code": row["default_code"],
            "list_price": row.get("list_price", 0.0),
            "standard_price": row.get("standard_price", 0.0),
        }
        if uom_units:
            vals["uom_id"] = uom_units.id
        if is_storable_field:
            vals["is_storable"] = True
        if rec:
            rec.write(vals)
            updated += 1
        else:
            rec = Template.create(vals)
            created += 1
        _set_stock(rec, row.get("qty_available", 0))
    return created, updated


def _set_stock(template, qty):
    """Dat ton kho bang cach dieu chinh inventory_quantity tren stock.quant."""
    if not qty:
        return
    try:
        location = env.ref("stock.stock_location_stock")
    except Exception:
        return
    product = template.product_variant_id
    Quant = env["stock.quant"]
    quant = Quant.search([("product_id", "=", product.id), ("location_id", "=", location.id)], limit=1)
    if not quant:
        quant = Quant.create(
            {"product_id": product.id, "location_id": location.id, "inventory_quantity": qty}
        )
    quant.write({"inventory_quantity": qty})
    quant.action_apply_inventory()


def ensure_accounting():
    """Dam bao co journal purchase + tai khoan expense toi thieu.

    DB moi cai `account` khong kem chart of accounts -> khong tao duoc
    vendor bill draft. Day la sandbox nen chi can journal + 1 account.
    """
    company = env.company
    Journal = env["account.journal"]
    Account = env["account.account"]
    acc = Account.search([("account_type", "=", "expense"), ("company_ids", "in", [company.id])], limit=1)
    if not acc:
        acc = Account.create(
            {
                "code": "610000",
                "name": "Chi phi demo (governed seed)",
                "account_type": "expense",
                "company_ids": [(4, company.id)],
            }
        )
    # Tai khoan payable/receivable mac dinh cho partner - khong co thi
    # Odoo khong tao duoc counterpart line khi tao bill.
    payable = Account.search(
        [("account_type", "=", "liability_payable"), ("company_ids", "in", [company.id])],
        limit=1,
    )
    if not payable:
        payable = Account.create(
            {
                "code": "331000",
                "name": "Phai tra nha cung cap (governed seed)",
                "account_type": "liability_payable",
                "reconcile": True,
                "company_ids": [(4, company.id)],
            }
        )
    receivable = Account.search(
        [("account_type", "=", "asset_receivable"), ("company_ids", "in", [company.id])],
        limit=1,
    )
    if not receivable:
        receivable = Account.create(
            {
                "code": "131000",
                "name": "Phai thu khach hang (governed seed)",
                "account_type": "asset_receivable",
                "reconcile": True,
                "company_ids": [(4, company.id)],
            }
        )
    # Odoo 19 khong con ir.property: gan truc tiep len moi partner.
    env["res.partner"].search([]).write(
        {
            "property_account_payable_id": payable.id,
            "property_account_receivable_id": receivable.id,
        }
    )
    jr = Journal.search([("type", "=", "purchase"), ("company_id", "=", company.id)], limit=1)
    if not jr:
        jr = Journal.create(
            {
                "name": "Purchases",
                "code": "BILL",
                "type": "purchase",
                "company_id": company.id,
                "default_account_id": acc.id,
            }
        )
    return jr.id


def ai_tag_id():
    return env.ref(AI_TAG_XMLID).id
