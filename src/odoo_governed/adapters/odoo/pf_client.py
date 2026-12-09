"""PfClient: tool pf_* tren profile odoo_nh voi credential PER-USER.

Khac voi OdooAdapter (service user dung chung): moi loi goi pf_* giai ma API
key Odoo cua CHINH scoped key dang goi, tao transport Bearer key do, va kiem
lai uid that (`res.users.context_get`) khop `odoo_uid` da luu - lech thi tu
choi. Khong bao gio fallback sang service user.

Allowlist method CUNG: chi search_read/read/search_count tren pf.* +
2 quick-write method cua addon + `res.users.context_get` (verify uid).
TUYET DOI cam: get_quick_state (tu ghi default data), quick_delete_transaction,
quick_save_wallet, write/unlink/create truc tiep tren moi pf.*.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from odoo_governed.adapters.odoo.client import eval_domain
from odoo_governed.adapters.odoo.transport import OdooTransport
from odoo_governed.admin.crypto import decrypt_secret
from odoo_governed.auth.context import CallerContext
from odoo_governed.auth.odoo_credentials import UserCredentialStore
from odoo_governed.errors import ErrorCode, GovernedError

WALLET_FIELDS = ["id", "name", "icon", "color", "sequence", "initial_balance", "balance", "active"]
CATEGORY_FIELDS = ["id", "name", "tx_type", "icon", "color", "sequence", "active"]
BUDGET_FIELDS = ["id", "monthly_limit"]
TRANSACTION_FIELDS = [
    "id",
    "tx_type",
    "amount",
    "signed_amount",
    "wallet_id",
    "dest_wallet_id",
    "category_id",
    "tx_date",
    "month_key",
    "note",
]

# Allowlist cung: model -> tap method duoc goi qua JSON-2.
PF_METHOD_ALLOWLIST: dict[str, frozenset[str]] = {
    "pf.wallet": frozenset({"search_read", "read", "search_count"}),
    "pf.category": frozenset({"search_read", "read", "search_count"}),
    "pf.budget": frozenset({"search_read", "read", "search_count"}),
    "pf.transaction": frozenset(
        {"search_read", "read", "search_count", "quick_add_transaction", "quick_set_monthly_budget"}
    ),
    # chi de verify uid cua Bearer key (tra {"uid", "lang", "tz"})
    "res.users": frozenset({"context_get"}),
}

# Method cam tuyet doi tren pf_*: khong sua/xoa giao dich, khong sua vi,
# khong get_quick_state (method nay tu tao du lieu mac dinh - side-effect ghi).
PF_FORBIDDEN_METHODS: frozenset[str] = frozenset(
    {
        "write",
        "unlink",
        "create",
        "quick_delete_transaction",
        "quick_save_wallet",
        "get_quick_state",
        "execute_kw",
        "eval",
    }
)


def assert_pf_allowed(model: str, method: str) -> None:
    """Raise POLICY_VIOLATION neu model/method nam ngoai pf allowlist."""
    if method in PF_FORBIDDEN_METHODS:
        raise GovernedError(
            ErrorCode.POLICY_VIOLATION,
            f"Method '{method}' bi cam tuyet doi tren personal finance",
        )
    allowed = PF_METHOD_ALLOWLIST.get(model)
    if allowed is None or method not in allowed:
        raise GovernedError(
            ErrorCode.POLICY_VIOLATION,
            f"Thao tac '{method}' tren '{model}' nam ngoai pf allowlist",
        )


def _m2o(v: Any) -> int | None:
    """many2one [id, name] -> id; False/None -> None."""
    if isinstance(v, (list, tuple)) and v:
        return int(v[0])
    if v:
        return int(v)
    return None


class PfClient:
    """Business calls tren transport cua 1 user (Bearer key cua user do).

    `uid` = uid da verify qua context_get. Moi doc `pf.*` (search_read/read/
    search_count) duoc phong thu 2 lop:
    1. Domain gui len Odoo AND them ('user_id','=',uid).
    2. Ket qua loc lai theo user_id phia MCP truoc khi tra - du record rule
       Odoo cau hinh sai thi cung khong lo du lieu user khac.
    """

    def __init__(self, transport: OdooTransport, *, uid: int | None = None) -> None:
        self._t = transport
        self._uid = uid

    def verify_uid(self) -> int:
        """Uid that cua Bearer key (res.users.context_get)."""
        assert_pf_allowed("res.users", "context_get")
        result = self._t.call("res.users", "context_get")
        uid = (result or {}).get("uid") if isinstance(result, dict) else None
        if uid is None:
            raise GovernedError(
                ErrorCode.ODOO_UNAVAILABLE,
                "Odoo khong tra uid qua res.users.context_get",
            )
        return int(uid)

    # ---------- Tier 0 ----------

    def _guarded_domain(
        self, model: str, domain: list[Any], fields: list[str]
    ) -> tuple[list[Any], list[str]]:
        """Doc pf.* bat buoc uid + AND domain user_id=uid + lay field user_id."""
        if not model.startswith("pf."):
            return domain, fields
        if self._uid is None:
            raise GovernedError(
                ErrorCode.POLICY_VIOLATION,
                f"Doc '{model}' can uid da verify - tu choi (fail-closed)",
            )
        out_domain = [*list(domain or []), ["user_id", "=", self._uid]]
        out_fields = list(fields or [])
        if "user_id" not in out_fields:
            out_fields.append("user_id")
        return out_domain, out_fields

    def _filter_user_rows(self, model: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Loc lai phia MCP: chi giu row user_id == uid da verify."""
        if not model.startswith("pf."):
            return rows
        return [r for r in rows if r.get("user_id") == self._uid]

    def _search_read(
        self,
        model: str,
        domain: list[Any],
        fields: list[str],
        *,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        assert_pf_allowed(model, "search_read")
        domain, fields = self._guarded_domain(model, domain, fields)
        result = self._t.call(
            model, "search_read", kwargs={"domain": domain, "fields": fields, "limit": limit}
        )
        return self._filter_user_rows(model, list(result or []))

    def read(self, model: str, ids: list[int], fields: list[str]) -> list[dict[str, Any]]:
        assert_pf_allowed(model, "read")
        if model.startswith("pf.") and self._uid is None:
            raise GovernedError(
                ErrorCode.POLICY_VIOLATION,
                f"Doc '{model}' can uid da verify - tu choi (fail-closed)",
            )
        fields = list(fields or [])
        if model.startswith("pf.") and "user_id" not in fields:
            fields.append("user_id")
        result = self._t.call(model, "read", ids=ids, kwargs={"fields": fields})
        return self._filter_user_rows(model, list(result or []))

    def search_count(self, model: str, domain: list[Any]) -> int:
        assert_pf_allowed(model, "search_count")
        domain, _ = self._guarded_domain(model, domain, [])
        result = self._t.call(model, "search_count", kwargs={"domain": domain})
        return int(result or 0)

    def list_wallets(self) -> list[dict[str, Any]]:
        return self._search_read("pf.wallet", [["active", "=", True]], WALLET_FIELDS)

    def list_categories(self) -> list[dict[str, Any]]:
        return self._search_read("pf.category", [["active", "=", True]], CATEGORY_FIELDS)

    def get_budget(self) -> dict[str, Any] | None:
        rows = self._search_read("pf.budget", [], BUDGET_FIELDS, limit=1)
        return rows[0] if rows else None

    def list_transactions(self, month: str) -> list[dict[str, Any]]:
        return self._search_read(
            "pf.transaction",
            [["month_key", "=", month]],
            TRANSACTION_FIELDS,
        )

    def get_state(self, month: str) -> dict[str, Any]:
        """search_read tren 4 model pf.* - KHONG get_quick_state (method do
        tu tao wallet/category mac dinh = side-effect ghi)."""
        wallets = self.list_wallets()
        categories = self.list_categories()
        budget = self.get_budget()
        txs = self.list_transactions(month)
        income = sum(float(t.get("amount") or 0) for t in txs if t.get("tx_type") == "income")
        expense = sum(float(t.get("amount") or 0) for t in txs if t.get("tx_type") == "expense")
        return {
            "month": month,
            # So du do Odoo tinh (computed field `balance`) - khong tu tinh.
            "total_balance": sum(float(w.get("balance") or 0) for w in wallets),
            "month_income": income,
            "month_expense": expense,
            "monthly_limit": float((budget or {}).get("monthly_limit") or 0),
            "budget": budget,
            "wallets": wallets,
            "categories": categories,
            "transactions": txs,
        }

    # ---------- Tier 1 (chi 2 quick-write method allowlist) ----------

    def quick_add_transaction(self, payload: dict[str, Any]) -> dict[str, Any]:
        assert_pf_allowed("pf.transaction", "quick_add_transaction")
        result = self._t.call("pf.transaction", "quick_add_transaction", kwargs={"payload": payload})
        return dict(result or {})

    def quick_set_monthly_budget(self, limit_amount: float) -> dict[str, Any]:
        assert_pf_allowed("pf.transaction", "quick_set_monthly_budget")
        result = self._t.call(
            "pf.transaction",
            "quick_set_monthly_budget",
            kwargs={"limit_amount": limit_amount},
        )
        return dict(result or {})


@dataclass(frozen=True)
class PfSession:
    """Phien Odoo per-user da verify uid."""

    transport: OdooTransport
    odoo_uid: int
    odoo_login: str
    scoped_key_id: str


class PfCredentialResolver:
    """scoped_key -> credential -> Bearer transport da verify uid.

    - Credential thieu/het han -> AUTH_DENIED (fail-closed).
    - Thieu/sai ADMIN_MASTER_KEY -> GovernedError (fail-closed, decrypt_secret).
    - uid that != odoo_uid luu -> POLICY_VIOLATION (credential map sai).
    - Cache plaintext key: TTL `cache_ttl_s` (mac dinh 3s) + gioi han
      `cache_max_entries`; invalidate() ngay khi admin revoke/rotate.
    """

    def __init__(
        self,
        *,
        store: UserCredentialStore,
        master_key: Callable[[], str],
        transport_factory: Callable[[str], OdooTransport],
        cache_ttl_s: float = 3.0,
        cache_max_entries: int = 256,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store = store
        self._master_key = master_key
        self._factory = transport_factory
        self._ttl = cache_ttl_s
        self._max_entries = max(1, cache_max_entries)
        self._clock = clock
        # scoped_key_id -> (timestamp, enc_token, plaintext): invalidate khi
        # token doi (key da xoay) hoac qua TTL.
        self._decrypt_cache: dict[str, tuple[float, str, str]] = {}

    def _decrypt(self, scoped_key_id: str, enc_token: str) -> str:
        cached = self._decrypt_cache.get(scoped_key_id)
        now = self._clock()
        if cached is not None and cached[1] == enc_token and now - cached[0] <= self._ttl:
            return cached[2]
        plaintext = decrypt_secret(self._master_key(), enc_token)
        self._cache_put(scoped_key_id, now, enc_token, plaintext)
        return plaintext

    def _cache_put(self, scoped_key_id: str, now: float, enc_token: str, plaintext: str) -> None:
        """Ghi cache co gioi han: don entry het han, roi evict entry cu nhat."""
        for k in [k for k, v in self._decrypt_cache.items() if now - v[0] > self._ttl]:
            del self._decrypt_cache[k]
        while len(self._decrypt_cache) >= self._max_entries:
            oldest = min(self._decrypt_cache, key=lambda k: self._decrypt_cache[k][0])
            del self._decrypt_cache[oldest]
        self._decrypt_cache[scoped_key_id] = (now, enc_token, plaintext)

    def verify_key_uid(self, api_key: str) -> int:
        """Uid that cua 1 plaintext api_key - luc admin attach credential."""
        return PfClient(self._factory(api_key)).verify_uid()

    def resolve(self, ctx: CallerContext) -> PfSession:
        if not ctx.key_id:
            raise GovernedError(
                ErrorCode.AUTH_DENIED,
                "Caller khong phai scoped key - khong co Odoo credential per-user",
            )
        cred = self._store.get(ctx.key_id, ctx.env)
        if cred is None:
            raise GovernedError(
                ErrorCode.AUTH_DENIED,
                "Scoped key chua gan Odoo credential - dung Admin Console de gan",
            )
        if cred.is_expired():
            raise GovernedError(
                ErrorCode.AUTH_DENIED,
                "Odoo API key cua user da het han - admin can gan key moi",
            )
        api_key = self._decrypt(ctx.key_id, cred.api_key_enc)
        transport = self._factory(api_key)
        uid = PfClient(transport).verify_uid()
        if uid != cred.odoo_uid:
            raise GovernedError(
                ErrorCode.POLICY_VIOLATION,
                f"uid that ({uid}) khong khop odoo_uid da luu ({cred.odoo_uid}) - tu choi",
                detail={"odoo_model": "res.users"},
            )
        return PfSession(
            transport=transport,
            odoo_uid=uid,
            odoo_login=cred.odoo_login,
            scoped_key_id=cred.scoped_key_id,
        )

    def invalidate(self, scoped_key_id: str) -> None:
        self._decrypt_cache.pop(scoped_key_id, None)


class FakeUserOdooBackend:
    """Backend gia mo phong Odoo + record rule `user_id = uid` cho test pf_*.

    - `api_keys`: map api_key Odoo -> uid; key khong biet -> AUTH_DENIED
      (mo phong Odoo 401).
    - Moi row pf.* deu co `user_id`; transport cua uid chi thay/sua row co
      user_id == uid do - khong co cach nao cham du lieu user khac.
    - `quick_*` mo phong lai constraint cua addon (validation, user_id = uid).
    - `leak=True`: mo phong record rule cau hinh SAI - doc tra ve du lieu moi
      user (ca domain bi bo qua), de test lop loc user_id phia MCP.
    """

    def __init__(
        self,
        *,
        api_keys: dict[str, int],
        db: str = "odoo_nh",
        fixtures: dict[str, list[dict[str, Any]]] | None = None,
        leak: bool = False,
    ) -> None:
        self.leak = leak
        self.domains: list[tuple[str, list[Any]]] = []  # (model, domain) da gui len
        self._api_keys = dict(api_keys)
        self._db = db
        self._rows: dict[str, list[dict[str, Any]]] = {
            "pf.wallet": [],
            "pf.category": [],
            "pf.budget": [],
            "pf.transaction": [],
        }
        for model, rows in (fixtures or {}).items():
            self._rows.setdefault(model, []).extend(dict(r) for r in rows)
        self._next_id = 10_000
        self.calls: list[tuple[int, str, str]] = []

    def transport_for(self, api_key: str) -> OdooTransport:
        return _FakeUserTransport(self, api_key)

    def rows(self, model: str, uid: int | None = None) -> list[dict[str, Any]]:
        out = self._rows.get(model, [])
        if uid is None:
            return [dict(r) for r in out]
        return [dict(r) for r in out if r.get("user_id") == uid]

    # ---------- noi bo (chi transport ben duoi goi) ----------

    def _uid_for(self, api_key: str) -> int:
        uid = self._api_keys.get(api_key)
        if uid is None:
            raise GovernedError(ErrorCode.AUTH_DENIED, "Odoo tu choi API key (401)")
        return uid

    def _new_id(self) -> int:
        self._next_id += 1
        return self._next_id

    def _balances(self, uid: int) -> dict[int, float]:
        """So du vi = initial + income - expense/transfer_out + transfer_in."""
        out: dict[int, float] = {}
        for w in self._rows["pf.wallet"]:
            if w.get("user_id") != uid:
                continue
            wid = int(w["id"])
            out[wid] = float(w.get("initial_balance") or 0)
        for t in self._rows["pf.transaction"]:
            if t.get("user_id") != uid:
                continue
            amount = float(t.get("amount") or 0)
            src_id = _m2o(t.get("wallet_id"))
            dst_id = _m2o(t.get("dest_wallet_id"))
            if t.get("tx_type") == "income" and src_id is not None and src_id in out:
                out[src_id] += amount
            elif t.get("tx_type") == "expense" and src_id is not None and src_id in out:
                out[src_id] -= amount
            elif t.get("tx_type") == "transfer":
                if src_id is not None and src_id in out:
                    out[src_id] -= amount
                if dst_id is not None and dst_id in out:
                    out[dst_id] += amount
        return out

    def _quick_state(self, uid: int) -> dict[str, Any]:
        balances = self._balances(uid)
        wallets = [w for w in self._rows["pf.wallet"] if w.get("user_id") == uid]
        cats = [c for c in self._rows["pf.category"] if c.get("user_id") == uid]
        budgets = [b for b in self._rows["pf.budget"] if b.get("user_id") == uid]
        txs = [t for t in self._rows["pf.transaction"] if t.get("user_id") == uid]
        txs.sort(key=lambda t: (str(t.get("tx_date") or ""), int(t.get("id") or 0)), reverse=True)
        return {
            "total_balance": sum(balances.values()),
            "monthly_limit": float((budgets[0] if budgets else {}).get("monthly_limit") or 0),
            "wallets": [{**w, "balance": balances.get(int(w["id"]), 0.0)} for w in wallets],
            "categories": list(cats),
            "recent": txs[:25],
        }

    def _quick_add(self, uid: int, payload: dict[str, Any]) -> dict[str, Any]:
        """Mo phong quick_add_transaction: validate nhu constraint addon."""
        tx_type = payload.get("tx_type") or "expense"
        amount = float(payload.get("amount") or 0)
        wallet_id = int(payload.get("wallet_id") or 0)
        dest_wallet_id = int(payload.get("dest_wallet_id") or 0) if tx_type == "transfer" else 0
        category_id = int(payload.get("category_id") or 0) if tx_type != "transfer" else 0

        def _wallet(wid: int) -> dict[str, Any] | None:
            return next(
                (w for w in self._rows["pf.wallet"] if int(w["id"]) == wid and w.get("user_id") == uid),
                None,
            )

        def _deny(msg: str) -> GovernedError:
            return GovernedError(ErrorCode.POLICY_VIOLATION, msg)

        if amount <= 0:
            raise GovernedError(ErrorCode.VALIDATION_ERROR, "So tien phai lon hon 0")
        if _wallet(wallet_id) is None:
            raise _deny("Vi nguon khong ton tai hoac khong thuoc user")
        row = {
            "id": self._new_id(),
            "user_id": uid,
            "tx_type": tx_type,
            "amount": amount,
            "wallet_id": wallet_id,
            "tx_date": payload.get("tx_date") or "2026-12-09",
            "note": (payload.get("note") or "").strip() or False,
        }
        if tx_type == "transfer":
            if not dest_wallet_id:
                raise GovernedError(ErrorCode.VALIDATION_ERROR, "Thieu vi nhan khi chuyen vi")
            if dest_wallet_id == wallet_id:
                raise GovernedError(ErrorCode.VALIDATION_ERROR, "Vi nguon va vi nhan phai khac nhau")
            if _wallet(dest_wallet_id) is None:
                raise _deny("Vi nhan khong ton tai hoac khong thuoc user")
            row["dest_wallet_id"] = dest_wallet_id
            row["category_id"] = False
        else:
            if not category_id:
                raise GovernedError(ErrorCode.VALIDATION_ERROR, "Thieu danh muc")
            cat = next(
                (
                    c
                    for c in self._rows["pf.category"]
                    if int(c["id"]) == category_id and c.get("user_id") == uid
                ),
                None,
            )
            if cat is None:
                raise _deny("Danh muc khong ton tai hoac khong thuoc user")
            if cat.get("tx_type") != tx_type:
                raise GovernedError(ErrorCode.VALIDATION_ERROR, "Danh muc khong dung loai giao dich")
            row["category_id"] = category_id
            row["dest_wallet_id"] = False
        row["month_key"] = str(row["tx_date"])[:7]
        self._rows["pf.transaction"].append(row)
        return self._quick_state(uid)

    def _quick_budget(self, uid: int, limit_amount: float) -> dict[str, Any]:
        val = max(0.0, float(limit_amount or 0))
        budget = next((b for b in self._rows["pf.budget"] if b.get("user_id") == uid), None)
        if budget is None:
            self._rows["pf.budget"].append({"id": self._new_id(), "user_id": uid, "monthly_limit": val})
        else:
            budget["monthly_limit"] = val
        return self._quick_state(uid)


class _FakeUserTransport:
    """OdooTransport gan voi 1 uid: record rule user_id = uid."""

    def __init__(self, backend: FakeUserOdooBackend, api_key: str) -> None:
        self._b = backend
        self._uid = backend._uid_for(api_key)

    def db_name(self) -> str:
        return self._b._db

    def call(
        self,
        model: str,
        method: str,
        *,
        ids: list[int] | None = None,
        kwargs: dict[str, Any] | None = None,
        context: dict[str, Any] | None = None,
    ) -> Any:
        b = self._b
        uid = self._uid
        b.calls.append((uid, model, method))
        if model == "res.users" and method == "context_get":
            return {"uid": uid, "lang": "vi_VN", "tz": "Asia/Ho_Chi_Minh"}
        assert_pf_allowed(model, method)
        if method == "search_read":
            domain = (kwargs or {}).get("domain") or []
            fields = (kwargs or {}).get("fields")
            b.domains.append((model, domain))
            if b.leak:
                # Record rule cau hinh sai: tra ve MOI user, bo qua domain.
                rows = [dict(r) for r in b._rows.get(model, [])]
            else:
                rows = [r for r in b._rows.get(model, []) if r.get("user_id") == uid]
                if model == "pf.wallet":
                    balances = b._balances(uid)
                    rows = [dict(r, balance=balances.get(int(r["id"]), 0.0)) for r in rows]
                rows = [r for r in rows if eval_domain(r, domain)]
            if fields:
                keep = set(fields) | {"id"}
                rows = [{k: v for k, v in r.items() if k in keep} for r in rows]
            return [dict(r) for r in rows]
        if method == "read":
            wanted = set(ids or [])
            if b.leak:
                return [dict(r) for r in b._rows.get(model, []) if int(r.get("id") or 0) in wanted]
            return [
                dict(r)
                for r in b._rows.get(model, [])
                if r.get("user_id") == uid and int(r.get("id") or 0) in wanted
            ]
        if method == "search_count":
            domain = (kwargs or {}).get("domain") or []
            b.domains.append((model, domain))
            if b.leak:
                return len(b._rows.get(model, []))
            return len(
                [r for r in b._rows.get(model, []) if r.get("user_id") == uid and eval_domain(r, domain)]
            )
        if method == "quick_add_transaction":
            return b._quick_add(uid, (kwargs or {}).get("payload") or {})
        if method == "quick_set_monthly_budget":
            return b._quick_budget(uid, float((kwargs or {}).get("limit_amount") or 0))
        raise GovernedError(ErrorCode.POLICY_VIOLATION, f"Fake backend khong ho tro {model}.{method}")
