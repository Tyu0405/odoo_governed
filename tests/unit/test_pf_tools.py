"""pf_* tools: credential per-user, record-rule isolation, fail-closed, audit.

Toan bo test chay tren FakeUserOdooBackend - mo phong record rule
`user_id = uid` cua Odoo, KHONG cham Odoo that.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from odoo_governed.adapters.odoo.client import OdooAdapter
from odoo_governed.adapters.odoo.pf_client import (
    FakeUserOdooBackend,
    PfCredentialResolver,
)
from odoo_governed.admin.crypto import encrypt_secret
from odoo_governed.admin.service import AdminService
from odoo_governed.admin.stores import InMemoryAuditReader, InMemoryEgressConfigStore
from odoo_governed.audit.logger import AuditLogger, InMemoryAuditStore
from odoo_governed.auth.keys import ApiKeyRecord, hash_api_key
from odoo_governed.auth.odoo_credentials import (
    InMemoryUserCredentialStore,
    UserOdooCredential,
)
from odoo_governed.auth.provider import ApiKeyAuthProvider
from odoo_governed.config import Settings
from odoo_governed.egress.filter import EgressFilter
from odoo_governed.errors import GovernedError
from odoo_governed.extract.extractor import FakeExtractor
from odoo_governed.extract.injection import InjectionScanner
from odoo_governed.policy.engine import load_policy
from odoo_governed.policy.killswitch import KillSwitch
from odoo_governed.policy.rate_limit import RateLimiter
from odoo_governed.server.contracts import FORBIDDEN_TOOL_NAMES, TOOL_CONTRACTS
from odoo_governed.server.handlers import Handlers
from odoo_governed.server.kernel import GovernedKernel
from tests.conftest import POLICY_PATH, invoke

MASTER = "test-master-key-pf-0001"
KEY_PF_A = "ogk_test_pf_user_a_001"
KEY_PF_B = "ogk_test_pf_user_b_001"
ODOO_KEY_A = "odoo-api-key-user-a"  # gia - chi de test
ODOO_KEY_B = "odoo-api-key-user-b"  # gia - chi de test
UID_A = 7
UID_B = 8
FUTURE = datetime.now(UTC) + timedelta(days=30)
PAST = datetime.now(UTC) - timedelta(days=1)


@pytest.fixture
def settings() -> Settings:
    return Settings(
        APP_ENV="sandbox",
        EXPECTED_ODOO_DB="odoo_sandbox",
        DATA_EGRESS_POLICY="local_only",
        PROD_LOCK=False,
        ADMIN_API_KEY="ogk_test_root_admin_99",
        ADMIN_MASTER_KEY=MASTER,
        ODOO_NH_BASE_URL="https://odoo.example.test",
        ODOO_NH_DB="odoo_nh",
    )


def _pf_key_record(key: str, key_id: str, caller: str) -> ApiKeyRecord:
    return ApiKeyRecord(
        key_id=key_id,
        env="sandbox",
        key_sha256=hash_api_key(key),
        caller_id=caller,
        caller_role="personal_finance",
    )


@pytest.fixture
def pf_backend() -> FakeUserOdooBackend:
    """Hai user Odoo hoan toan tách biet, moi user 1 wallet + categories."""
    return FakeUserOdooBackend(
        api_keys={ODOO_KEY_A: UID_A, ODOO_KEY_B: UID_B},
        fixtures={
            "pf.wallet": [
                {
                    "id": 1,
                    "user_id": UID_A,
                    "name": "Vi A",
                    "active": True,
                    "icon": "wallet",
                    "color": "#111",
                    "sequence": 1,
                    "initial_balance": 1000.0,
                },
                {
                    "id": 2,
                    "user_id": UID_B,
                    "name": "Vi B",
                    "active": True,
                    "icon": "wallet",
                    "color": "#222",
                    "sequence": 1,
                    "initial_balance": 5000.0,
                },
            ],
            "pf.category": [
                {
                    "id": 10,
                    "user_id": UID_A,
                    "name": "An uong A",
                    "tx_type": "expense",
                    "active": True,
                    "icon": "food",
                    "color": "#333",
                    "sequence": 1,
                },
                {
                    "id": 11,
                    "user_id": UID_A,
                    "name": "Luong A",
                    "tx_type": "income",
                    "active": True,
                    "icon": "salary",
                    "color": "#444",
                    "sequence": 2,
                },
                {
                    "id": 20,
                    "user_id": UID_B,
                    "name": "An uong B",
                    "tx_type": "expense",
                    "active": True,
                    "icon": "food",
                    "color": "#555",
                    "sequence": 1,
                },
            ],
            "pf.transaction": [
                {
                    "id": 100,
                    "user_id": UID_A,
                    "tx_type": "expense",
                    "amount": 100.0,
                    "wallet_id": 1,
                    "dest_wallet_id": False,
                    "category_id": 10,
                    "tx_date": "2026-12-05",
                    "month_key": "2026-12",
                    "note": "ca phe",
                },
                {
                    "id": 200,
                    "user_id": UID_B,
                    "tx_type": "expense",
                    "amount": 999.0,
                    "wallet_id": 2,
                    "dest_wallet_id": False,
                    "category_id": 20,
                    "tx_date": "2026-12-06",
                    "month_key": "2026-12",
                    "note": "bi mat B",
                },
            ],
        },
    )


@pytest.fixture
def pf_cred_store() -> InMemoryUserCredentialStore:
    return InMemoryUserCredentialStore()


@pytest.fixture
def pf_key_store(key_store) -> object:
    """Them 2 scoped key role personal_finance (key_id rieng)."""
    key_store.insert_key(_pf_key_record(KEY_PF_A, "kid-pf-a", "user-a"))
    key_store.insert_key(_pf_key_record(KEY_PF_B, "kid-pf-b", "user-b"))
    return key_store


def _attach(
    store: InMemoryUserCredentialStore,
    scoped_key_id: str,
    *,
    uid: int,
    odoo_key: str,
    expires_at: datetime = FUTURE,
) -> None:
    store.put(
        UserOdooCredential(
            scoped_key_id=scoped_key_id,
            env="sandbox",
            odoo_login=f"user-{uid}@example.com",
            odoo_uid=uid,
            api_key_enc=encrypt_secret(MASTER, odoo_key),
            api_key_masked=f"****{odoo_key[-4:]}",
            expires_at=expires_at,
        )
    )


@pytest.fixture
def pf_kernel(
    settings,
    pf_key_store,
    pf_backend,
    pf_cred_store,
    audit_store,
    flag_store,
    job_store,
) -> GovernedKernel:
    """Kernel + pf_resolver tren FakeUserOdooBackend (khong Odoo that)."""
    resolver = PfCredentialResolver(
        store=pf_cred_store,
        master_key=lambda: MASTER,
        transport_factory=pf_backend.transport_for,
        cache_ttl_s=3.0,
    )
    egress = EgressFilter("local_only")
    killswitch = KillSwitch(flag_store, cache_ttl=0.0)
    handlers = Handlers(
        settings=settings,
        adapter=OdooAdapter(pf_backend.transport_for(ODOO_KEY_A)),
        extractor=FakeExtractor(),
        job_store=job_store,
        killswitch=killswitch,
        egress=egress,
        scanner=InjectionScanner(),
        policy=load_policy(POLICY_PATH),
        pf_resolver=resolver,
    )
    return GovernedKernel(
        settings=settings,
        auth=ApiKeyAuthProvider(pf_key_store, admin_api_key=settings.admin_api_key),
        policy=load_policy(POLICY_PATH),
        killswitch=killswitch,
        rate_limiter=RateLimiter(),
        audit=AuditLogger(audit_store),
        handlers=handlers.as_dict(),
    )


def _audit_for(store: InMemoryAuditStore, tool: str) -> list:
    return [e for e in store.entries if e.tool_name == tool]


# ---------- get_state ----------


def test_pf_get_state_isolated_per_user(pf_kernel, pf_cred_store):
    _attach(pf_cred_store, "kid-pf-a", uid=UID_A, odoo_key=ODOO_KEY_A)
    resp = invoke(pf_kernel, KEY_PF_A, "pf_get_state", {"month": "2026-12"})
    assert resp["ok"] is True
    data = resp["data"]
    assert data["month"] == "2026-12"
    # Chi thay wallet/category/tx cua uid 7 - khong co du lieu uid 8.
    assert {w["id"] for w in data["wallets"]} == {1}
    assert {c["id"] for c in data["categories"]} == {10, 11}
    assert {t["id"] for t in data["transactions"]} == {100}
    # So du do "Odoo" (fake) tinh: 1000 - 100 = 900
    assert data["total_balance"] == 900.0
    # Citation cho moi transaction
    assert any("pf.transaction#100" in c for c in resp["citations"])


def test_pf_get_state_user_b_cannot_see_a(pf_kernel, pf_cred_store):
    _attach(pf_cred_store, "kid-pf-b", uid=UID_B, odoo_key=ODOO_KEY_B)
    resp = invoke(pf_kernel, KEY_PF_B, "pf_get_state", {"month": "2026-12"})
    assert resp["ok"] is True
    assert {t["id"] for t in resp["data"]["transactions"]} == {200}
    assert {w["id"] for w in resp["data"]["wallets"]} == {2}


def test_pf_get_state_no_credential_denied(pf_kernel):
    resp = invoke(pf_kernel, KEY_PF_A, "pf_get_state", {"month": "2026-12"})
    assert resp["ok"] is False
    assert resp["error"]["code"] == "AUTH_DENIED"


def test_pf_get_state_expired_credential_denied(pf_kernel, pf_cred_store, audit_store):
    _attach(pf_cred_store, "kid-pf-a", uid=UID_A, odoo_key=ODOO_KEY_A, expires_at=PAST)
    resp = invoke(pf_kernel, KEY_PF_A, "pf_get_state", {"month": "2026-12"})
    assert resp["ok"] is False
    assert resp["error"]["code"] == "AUTH_DENIED"
    # Deny duoc audit day du
    entries = _audit_for(audit_store, "pf_get_state")
    assert entries and entries[-1].status == "BLOCKED"


def test_pf_uid_mismatch_rejected_and_audited(pf_kernel, pf_cred_store, audit_store):
    """Credential map sai uid: key giai ma ra uid 7 nhung luu uid 8 -> chan."""
    _attach(pf_cred_store, "kid-pf-a", uid=UID_B, odoo_key=ODOO_KEY_A)
    resp = invoke(pf_kernel, KEY_PF_A, "pf_get_state", {"month": "2026-12"})
    assert resp["ok"] is False
    assert resp["error"]["code"] == "POLICY_VIOLATION"
    entries = _audit_for(audit_store, "pf_get_state")
    assert entries and entries[-1].status == "BLOCKED"
    assert "khong khop" in (entries[-1].deny_reason or "")


def test_pf_other_roles_rbac_denied(pf_kernel, pf_cred_store):
    """Role finance khong co pf_* trong allow -> RBAC chan truoc ca credential."""
    from tests.conftest import KEY_FINANCE

    resp = invoke(pf_kernel, KEY_FINANCE, "pf_get_state", {"month": "2026-12"})
    assert resp["ok"] is False
    assert resp["error"]["code"] == "RBAC_FORBIDDEN"


def test_pf_wrong_month_rejected(pf_kernel, pf_cred_store):
    _attach(pf_cred_store, "kid-pf-a", uid=UID_A, odoo_key=ODOO_KEY_A)
    resp = invoke(pf_kernel, KEY_PF_A, "pf_get_state", {"month": "2026-13"})
    assert resp["ok"] is False
    assert resp["error"]["code"] == "VALIDATION_ERROR"


# ---------- add_transaction ----------


def test_pf_add_transaction_happy_path(pf_kernel, pf_cred_store, pf_backend):
    _attach(pf_cred_store, "kid-pf-a", uid=UID_A, odoo_key=ODOO_KEY_A)
    resp = invoke(
        pf_kernel,
        KEY_PF_A,
        "pf_add_transaction",
        {
            "tx_type": "expense",
            "amount": 250.0,
            "wallet_id": 1,
            "category_id": 10,
            "tx_date": "2026-12-09",
            "note": "an trua",
        },
    )
    assert resp["ok"] is True, resp["error"]
    # Row moi thuoc user A
    txs = pf_backend.rows("pf.transaction", UID_A)
    assert len(txs) == 2
    assert any(t["amount"] == 250.0 and t["user_id"] == UID_A for t in txs)


def test_pf_add_transaction_cross_user_wallet_denied(pf_kernel, pf_cred_store, pf_backend):
    """User A tampering wallet_id sang vi cua user B -> chan, khong ghi."""
    _attach(pf_cred_store, "kid-pf-a", uid=UID_A, odoo_key=ODOO_KEY_A)
    resp = invoke(
        pf_kernel,
        KEY_PF_A,
        "pf_add_transaction",
        {"tx_type": "expense", "amount": 50.0, "wallet_id": 2, "category_id": 10},
    )
    assert resp["ok"] is False
    assert resp["error"]["code"] == "VALIDATION_ERROR"
    assert len(pf_backend.rows("pf.transaction")) == 2  # khong co row moi


def test_pf_add_transaction_cross_user_category_denied(pf_kernel, pf_cred_store):
    _attach(pf_cred_store, "kid-pf-a", uid=UID_A, odoo_key=ODOO_KEY_A)
    resp = invoke(
        pf_kernel,
        KEY_PF_A,
        "pf_add_transaction",
        {"tx_type": "expense", "amount": 50.0, "wallet_id": 1, "category_id": 20},
    )
    assert resp["ok"] is False
    assert resp["error"]["code"] == "VALIDATION_ERROR"


def test_pf_add_transaction_dry_run_writes_nothing(pf_kernel, pf_cred_store, pf_backend):
    _attach(pf_cred_store, "kid-pf-a", uid=UID_A, odoo_key=ODOO_KEY_A)
    resp = invoke(
        pf_kernel,
        KEY_PF_A,
        "pf_add_transaction",
        {
            "tx_type": "expense",
            "amount": 999.0,
            "wallet_id": 1,
            "category_id": 10,
            "dry_run": True,
        },
    )
    assert resp["ok"] is True
    assert resp["data"]["dry_run"] is True
    assert len(pf_backend.rows("pf.transaction")) == 2


def test_pf_add_transaction_strict_validation(pf_kernel, pf_cred_store):
    _attach(pf_cred_store, "kid-pf-a", uid=UID_A, odoo_key=ODOO_KEY_A)
    for args in [
        {"tx_type": "expense", "amount": 0, "wallet_id": 1, "category_id": 10},
        {"tx_type": "expense", "amount": -5, "wallet_id": 1, "category_id": 10},
        {"tx_type": "hack", "amount": 5, "wallet_id": 1, "category_id": 10},
        {"tx_type": "expense", "amount": 5, "wallet_id": 1, "category_id": 10, "evil": 1},
    ]:
        resp = invoke(pf_kernel, KEY_PF_A, "pf_add_transaction", args)
        assert resp["ok"] is False, args
        assert resp["error"]["code"] == "VALIDATION_ERROR"


# ---------- set_budget ----------


def test_pf_set_budget_writes_own_row(pf_kernel, pf_cred_store, pf_backend):
    _attach(pf_cred_store, "kid-pf-a", uid=UID_A, odoo_key=ODOO_KEY_A)
    resp = invoke(pf_kernel, KEY_PF_A, "pf_set_budget", {"limit_amount": 3000.0})
    assert resp["ok"] is True, resp["error"]
    budgets = pf_backend.rows("pf.budget", UID_A)
    assert len(budgets) == 1 and budgets[0]["monthly_limit"] == 3000.0
    # User B khong bi anh huong
    assert pf_backend.rows("pf.budget", UID_B) == []


def test_pf_set_budget_dry_run(pf_kernel, pf_cred_store, pf_backend):
    _attach(pf_cred_store, "kid-pf-a", uid=UID_A, odoo_key=ODOO_KEY_A)
    resp = invoke(pf_kernel, KEY_PF_A, "pf_set_budget", {"limit_amount": 1.0, "dry_run": True})
    assert resp["ok"] is True
    assert pf_backend.rows("pf.budget") == []


# ---------- allowlist / forbidden surface ----------


def test_forbidden_pf_tools_absent_from_surface():
    for name in ("pf_delete_transaction", "pf_save_wallet", "pf_update_transaction"):
        assert name in FORBIDDEN_TOOL_NAMES
        assert name not in TOOL_CONTRACTS


def test_forbidden_pf_tool_invoke_denied(pf_kernel):
    resp = invoke(pf_kernel, KEY_PF_A, "pf_delete_transaction", {"id": 100})
    assert resp["ok"] is False
    assert "khong ton tai" in resp["error"]["message"]


def test_pf_method_allowlist_blocks_forbidden_methods(pf_backend):
    """write/unlink/get_quick_state/quick_delete_* bi chan ngay tai backend."""
    t = pf_backend.transport_for(ODOO_KEY_A)
    for method in (
        "write",
        "unlink",
        "create",
        "get_quick_state",
        "quick_delete_transaction",
        "quick_save_wallet",
    ):
        with pytest.raises(GovernedError):
            t.call("pf.transaction", method, kwargs={})


def test_pf_get_state_never_calls_get_quick_state(pf_kernel, pf_cred_store, pf_backend):
    _attach(pf_cred_store, "kid-pf-a", uid=UID_A, odoo_key=ODOO_KEY_A)
    invoke(pf_kernel, KEY_PF_A, "pf_get_state", {"month": "2026-12"})
    called = {m for _, _, m in pf_backend.calls}
    assert "get_quick_state" not in called
    assert "search_read" in called


# ---------- audit ----------


def test_pf_calls_fully_audited(pf_kernel, pf_cred_store, audit_store):
    _attach(pf_cred_store, "kid-pf-a", uid=UID_A, odoo_key=ODOO_KEY_A)
    invoke(pf_kernel, KEY_PF_A, "pf_get_state", {"month": "2026-12"})
    invoke(
        pf_kernel,
        KEY_PF_A,
        "pf_add_transaction",
        {"tx_type": "expense", "amount": 10.0, "wallet_id": 1, "category_id": 10},
    )
    entries = audit_store.entries
    pf_entries = [e for e in entries if e.tool_name.startswith("pf_")]
    assert len(pf_entries) == 2
    assert all(e.caller_id == "user-a" for e in pf_entries)
    assert all(e.policy_decision == "ALLOW" for e in pf_entries)


def test_pf_audit_never_contains_odoo_key(pf_kernel, pf_cred_store, audit_store):
    _attach(pf_cred_store, "kid-pf-a", uid=UID_A, odoo_key=ODOO_KEY_A)
    invoke(pf_kernel, KEY_PF_A, "pf_get_state", {"month": "2026-12"})
    for e in audit_store.entries:
        blob = str(e.sanitized_args) + str(e.deny_reason)
        assert ODOO_KEY_A not in blob
        assert "gcm1." not in blob


# ---------- fail-closed khi thieu master key ----------


def test_pf_resolve_fail_closed_without_master_key(
    pf_key_store, pf_backend, pf_cred_store, settings, audit_store
):
    _attach(pf_cred_store, "kid-pf-a", uid=UID_A, odoo_key=ODOO_KEY_A)
    resolver = PfCredentialResolver(
        store=pf_cred_store,
        master_key=lambda: "",  # ADMIN_MASTER_KEY trong
        transport_factory=pf_backend.transport_for,
    )
    ctx = ApiKeyAuthProvider(pf_key_store).resolve(KEY_PF_A, "sandbox")
    with pytest.raises(GovernedError):
        resolver.resolve(ctx)


# ---------- AdminService credential ops ----------


@pytest.fixture
def pf_admin_service(settings, pf_key_store, pf_cred_store, audit_store, flag_store):
    return AdminService(
        settings=settings,
        flag_store=flag_store,
        audit_logger=AuditLogger(audit_store),
        audit_reader=InMemoryAuditReader(audit_store),
        key_store=pf_key_store,
        egress_config_store=InMemoryEgressConfigStore(),
        killswitch=KillSwitch(flag_store, cache_ttl=0.0),
        egress=EgressFilter("local_only"),
        credential_store=pf_cred_store,
    )


def test_admin_attach_and_list_masked(pf_admin_service, pf_cred_store):
    out = pf_admin_service.attach_credential(
        scoped_key_id="kid-pf-a",
        odoo_login="user-a@example.com",
        odoo_uid=UID_A,
        odoo_api_key=ODOO_KEY_A,
        expires_at=FUTURE,
    )
    assert out["api_key_masked"] != ODOO_KEY_A
    assert "api_key_enc" not in out
    listed = pf_admin_service.list_credentials()["credentials"]
    assert len(listed) == 1
    assert ODOO_KEY_A not in str(listed)
    # Stored: da ma hoa, giai nguoc duoc
    cred = pf_cred_store.get("kid-pf-a", "sandbox")
    assert cred is not None and cred.api_key_enc.startswith("gcm1.")


def test_admin_attach_requires_expiry(pf_admin_service):
    with pytest.raises(GovernedError):
        pf_admin_service.attach_credential(
            scoped_key_id="kid-pf-a",
            odoo_login="a@b.c",
            odoo_uid=UID_A,
            odoo_api_key=ODOO_KEY_A,
            expires_at=None,
        )


def test_admin_attach_rejects_unknown_scoped_key(pf_admin_service):
    with pytest.raises(GovernedError):
        pf_admin_service.attach_credential(
            scoped_key_id="kid-khong-ton-tai",
            odoo_login="a@b.c",
            odoo_uid=UID_A,
            odoo_api_key=ODOO_KEY_A,
            expires_at=FUTURE,
        )


def test_admin_revoke_credential(pf_admin_service, pf_cred_store):
    _attach(pf_cred_store, "kid-pf-a", uid=UID_A, odoo_key=ODOO_KEY_A)
    out = pf_admin_service.revoke_credential(scoped_key_id="kid-pf-a", reason="test revoke")
    assert out["revoked"] is True
    assert pf_cred_store.get("kid-pf-a", "sandbox") is None


def test_admin_credential_ops_audited(pf_admin_service, audit_store):
    pf_admin_service.attach_credential(
        scoped_key_id="kid-pf-a",
        odoo_login="a@b.c",
        odoo_uid=UID_A,
        odoo_api_key=ODOO_KEY_A,
        expires_at=FUTURE,
    )
    pf_admin_service.revoke_credential(scoped_key_id="kid-pf-a", reason="rotate")
    names = {e.tool_name for e in audit_store.entries}
    assert "credential_attach" in names
    assert "credential_revoke" in names
    for e in audit_store.entries:
        if e.tool_name.startswith("credential_"):
            assert e.tool_tier == "admin_control"
            assert ODOO_KEY_A not in str(e.sanitized_args)
