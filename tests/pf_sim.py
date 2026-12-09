"""Fixture Odoo mo phong 'da demo seed-pf' cho test P4-3 (eval + injection).

Build FakeOdooTransport(filter_domains=True) tu sandbox/seed_data/pf_data.json
voi cau truc row y het Odoo that: user_id raw int, many2one [id, name],
balance tinh theo dung cong thuc compute cua model pf.wallet.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from odoo_governed.adapters.odoo.client import FakeOdooTransport
from odoo_governed.pf_eval.source import wallet_balance_spec

SEED_DIR = Path(__file__).resolve().parents[1] / "sandbox" / "seed_data"
PF_DATA_PATH = SEED_DIR / "pf_data.json"
USER_IDS = {"A": 21, "B": 22}


def load_pf_spec() -> dict[str, Any]:
    return json.loads(PF_DATA_PATH.read_text(encoding="utf-8"))


def pf_fake_transport() -> FakeOdooTransport:
    """Odoo gia da seed hsoft_personal_finance: 2 user A/B + du lieu pf."""
    spec = load_pf_spec()
    users: list[dict] = []
    wallets: list[dict] = []
    cats: list[dict] = []
    budgets: list[dict] = []
    txs: list[dict] = []
    wid_by_ref: dict[str, int] = {}
    wname_by_ref: dict[str, str] = {}
    cid_by_name: dict[tuple[str, str], int] = {}

    for ukey, uspec in spec["users"].items():
        uid = USER_IDS[ukey]
        users.append({"id": uid, "login": uspec["login"], "name": uspec["name"]})
        budgets.append({"id": 30 + uid, "user_id": uid, "monthly_limit": uspec["budget_monthly"]})
        for i, w in enumerate(uspec["wallets"]):
            wid = 100 * uid + i
            wid_by_ref[w["ref"]] = wid
            wname_by_ref[w["ref"]] = w["name"]
            wallets.append(
                {
                    "id": wid,
                    "user_id": uid,
                    "name": w["name"],
                    "initial_balance": w.get("initial_balance", 0.0),
                    # cung cong thuc voi _compute_balance cua model pf.wallet
                    "balance": wallet_balance_spec(uspec, w["ref"]),
                    "sequence": w.get("sequence", 10),
                }
            )
        for i, c in enumerate(uspec["categories"]):
            cid = 200 * uid + i
            cid_by_name[(ukey, c["name"])] = cid
            cats.append(
                {
                    "id": cid,
                    "user_id": uid,
                    "name": c["name"],
                    "tx_type": c["tx_type"],
                    "sequence": c.get("sequence", 10),
                }
            )

    n = 0
    for ukey, uspec in spec["users"].items():
        uid = USER_IDS[ukey]
        for t in uspec["transactions"]:
            n += 1
            wid = wid_by_ref[t["wallet"]]
            row: dict[str, Any] = {
                "id": 1000 + n,
                "user_id": uid,
                "tx_type": t["tx_type"],
                "amount": t["amount"],
                "tx_date": t["tx_date"],
                "wallet_id": [wid, wname_by_ref[t["wallet"]]],
                "note": f"[{t['ref']}] {t.get('note') or ''}",
            }
            if t["tx_type"] == "transfer":
                did = wid_by_ref[t["dest_wallet"]]
                row["dest_wallet_id"] = [did, wname_by_ref[t["dest_wallet"]]]
                row["category_id"] = False
            else:
                cid = cid_by_name[(ukey, t["category"])]
                row["category_id"] = [cid, t["category"]]
                row["dest_wallet_id"] = False
            txs.append(row)

    return FakeOdooTransport(
        {
            "res.users": users,
            "pf.wallet": wallets,
            "pf.category": cats,
            "pf.budget": budgets,
            "pf.transaction": txs,
        },
        db="odoo_sandbox",
        filter_domains=True,
    )
