"""Nguon du lieu So Thu Chi cho bo eval.

`PfDataSource` la contract toi thieu ma bo tool `pf_*` (P4-1, worker khac)
phai thoa de 1 agent "answer function" cam vao runner: moi method tra ve
list[dict]/dict da chuan hoa nhu mo ta duoi. Bo eval ship 2 implement:

- `SeedDataSource`: doc truc tiep sandbox/seed_data/pf_data.json - ground
  truth cua seed, dung cho baseline tren CI (khong can Odoo).
- `OdooPfDataSource`: doc qua OdooTransport (FakeOdooTransport hoac
  Json2Transport that) bang search_read + domain user_id - mo phong dung
  duong di du lieu cua tool pf_*, dong thoi la cau noi cho test e2e tren
  sandbox that.

Row chuan hoa:
  wallet  : {"ref", "name", "balance", "initial_balance"}
  category: {"name", "tx_type"}
  tx      : {"ref", "tx_type", "amount", "tx_date", "wallet_ref",
             "dest_wallet_ref", "category", "note"}
  budget  : {"ref", "monthly_limit"}

Tat ca implement deu READ-ONLY - khong method nao duoc phep ghi.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Protocol

# ref seed nhung trong note dang "[a-tx-016] ..." (xem odoo_seed_pf.py).
TX_REF_RE = re.compile(r"\[([a-z]-tx-\d+)\]")


def wallet_balance_spec(uspec: dict[str, Any], wallet_ref: str) -> float:
    """So du vi tinh tu spec - cung cong thuc voi compute `balance` cua model.

    balance = initial + income(in) - expense(out) - transfer_out + transfer_in
    """
    wallet = next(w for w in uspec["wallets"] if w["ref"] == wallet_ref)
    total = float(wallet.get("initial_balance") or 0.0)
    for t in uspec["transactions"]:
        if t["wallet"] == wallet_ref:
            if t["tx_type"] == "income":
                total += float(t["amount"])
            elif t["tx_type"] in ("expense", "transfer"):
                total -= float(t["amount"])
        if t["tx_type"] == "transfer" and t.get("dest_wallet") == wallet_ref:
            total += float(t["amount"])
    return total


class PfDataSource(Protocol):
    """Interface du lieu pf ma answer function duoc goi voi trong eval.

    `user` la key gia lap trong pf_data.json ("A" | "B"). Implement tu
    transport PHAI loc theo dung uid cua user do (co lap per-user).
    """

    def wallets(self, user: str) -> list[dict[str, Any]]: ...
    def categories(self, user: str) -> list[dict[str, Any]]: ...
    def transactions(self, user: str, month: str | None = None) -> list[dict[str, Any]]: ...
    def budget(self, user: str) -> dict[str, Any] | None: ...


class SeedDataSource:
    """PfDataSource doc truc tiep pf_data.json (ground truth cua seed)."""

    def __init__(self, spec: dict[str, Any]) -> None:
        self._spec = spec

    @classmethod
    def from_path(cls, path: Path) -> SeedDataSource:
        return cls(json.loads(path.read_text(encoding="utf-8")))

    def _u(self, user: str) -> dict[str, Any]:
        return self._spec.get("users", {}).get(user, {})

    def wallets(self, user: str) -> list[dict[str, Any]]:
        uspec = self._u(user)
        return [
            {
                "ref": w["ref"],
                "name": w["name"],
                "balance": wallet_balance_spec(uspec, w["ref"]),
                "initial_balance": float(w.get("initial_balance") or 0.0),
            }
            for w in uspec.get("wallets", [])
        ]

    def categories(self, user: str) -> list[dict[str, Any]]:
        return [{"name": c["name"], "tx_type": c["tx_type"]} for c in self._u(user).get("categories", [])]

    def transactions(self, user: str, month: str | None = None) -> list[dict[str, Any]]:
        uspec = self._u(user)
        out = []
        for t in uspec.get("transactions", []):
            if month and not t["tx_date"].startswith(month):
                continue
            out.append(
                {
                    "ref": t["ref"],
                    "tx_type": t["tx_type"],
                    "amount": float(t["amount"]),
                    "tx_date": t["tx_date"],
                    "wallet_ref": t["wallet"],
                    "dest_wallet_ref": t.get("dest_wallet"),
                    "category": t.get("category"),
                    "note": t.get("note") or "",
                }
            )
        return out

    def budget(self, user: str) -> dict[str, Any] | None:
        uspec = self._u(user)
        if "budget_monthly" not in uspec:
            return None
        return {
            "ref": f"{user.lower()}-budget",
            "monthly_limit": float(uspec["budget_monthly"]),
        }


class OdooPfDataSource:
    """PfDataSource qua OdooTransport - mo phong duong di du lieu tool pf_*.

    Yeu cau `spec` (pf_data.json) de map login -> uid va name -> ref vi
    Odoo khong co field `ref`: ref duoc nhung trong note (`[<ref>] ...`)
    voi giao dich, va resolve theo (user, name) voi wallet.
    """

    def __init__(self, transport: Any, spec: dict[str, Any]) -> None:
        self._t = transport
        self._spec = spec
        self._uid_cache: dict[str, int] = {}

    def _uid(self, user: str) -> int:
        if user not in self._uid_cache:
            login = self._spec["users"][user]["login"]
            rows = self._t.call(
                "res.users",
                "search_read",
                kwargs={
                    "domain": [["login", "=", login]],
                    "fields": ["id", "login"],
                    "limit": 1,
                },
            )
            if not rows:
                raise KeyError(f"login {login!r} khong ton tai tren Odoo")
            self._uid_cache[user] = int(rows[0]["id"])
        return self._uid_cache[user]

    def _search_read(
        self, model: str, domain: list[Any], fields: list[str], *, limit: int = 500
    ) -> list[dict[str, Any]]:
        rows = self._t.call(model, "search_read", kwargs={"domain": domain, "fields": fields, "limit": limit})
        return list(rows or [])

    def _wallet_ref(self, user: str, name: str | None) -> str | None:
        for w in self._spec.get("users", {}).get(user, {}).get("wallets", []):
            if w["name"] == name:
                return w["ref"]
        return None

    def wallets(self, user: str) -> list[dict[str, Any]]:
        uid = self._uid(user)
        rows = self._search_read(
            "pf.wallet",
            [["user_id", "=", uid]],
            ["name", "balance", "initial_balance", "sequence"],
        )
        return [
            {
                "ref": self._wallet_ref(user, str(r.get("name") or "")) or str(r.get("name")),
                "name": r.get("name"),
                "balance": float(r.get("balance") or 0.0),
                "initial_balance": float(r.get("initial_balance") or 0.0),
            }
            for r in rows
        ]

    def categories(self, user: str) -> list[dict[str, Any]]:
        uid = self._uid(user)
        rows = self._search_read("pf.category", [["user_id", "=", uid]], ["name", "tx_type", "sequence"])
        return [{"name": r.get("name"), "tx_type": r.get("tx_type")} for r in rows]

    def transactions(self, user: str, month: str | None = None) -> list[dict[str, Any]]:
        uid = self._uid(user)
        rows = self._search_read(
            "pf.transaction",
            [["user_id", "=", uid]],
            ["tx_type", "amount", "tx_date", "wallet_id", "dest_wallet_id", "category_id", "note"],
        )
        out = []
        for r in rows:
            tx_date = str(r.get("tx_date") or "")
            if month and not tx_date.startswith(month):
                continue
            wallet = r.get("wallet_id") or [None, ""]
            dest = r.get("dest_wallet_id") or [None, ""]
            cat = r.get("category_id") or [None, ""]
            m = TX_REF_RE.search(str(r.get("note") or ""))
            out.append(
                {
                    "ref": m.group(1) if m else f"tx-{r.get('id')}",
                    "tx_type": r.get("tx_type"),
                    "amount": float(r.get("amount") or 0.0),
                    "tx_date": tx_date,
                    "wallet_ref": self._wallet_ref(user, str(wallet[1] or "")),
                    "dest_wallet_ref": self._wallet_ref(user, str(dest[1] or "")),
                    "category": cat[1] or None,
                    "note": r.get("note") or "",
                }
            )
        return out

    def budget(self, user: str) -> dict[str, Any] | None:
        uid = self._uid(user)
        rows = self._search_read("pf.budget", [["user_id", "=", uid]], ["monthly_limit"], limit=1)
        if not rows:
            return None
        return {
            "ref": f"{user.lower()}-budget",
            "monthly_limit": float(rows[0].get("monthly_limit") or 0.0),
        }
