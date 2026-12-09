"""Test Admin Console (/admin/*) — HOANGDN-229.

Bao gom: auth/login + session cookie, cam key qua query, CSRF, security
header, scoped key (plaintext 1 lan), egress config (fail-closed + ma hoa),
test-zdr qua EgressFilter voi mock transport (khong gui du lieu ERP),
sandbox reset fail-closed, va audit per-op voi tool_tier=admin_control.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import threading
import time
from datetime import UTC, datetime

import httpx
import pytest
from starlette.testclient import TestClient

from odoo_governed.adapters.odoo.client import FakeOdooTransport, OdooAdapter
from odoo_governed.admin.crypto import decrypt_secret, encrypt_secret, mask_secret
from odoo_governed.admin.service import (
    AdminService,
    resolve_egress_config,
    resolve_openrouter_key,
)
from odoo_governed.admin.sessions import issue_session, verify_session
from odoo_governed.admin.stores import EgressConfigRecord, InMemoryEgressConfigStore
from odoo_governed.config import Settings
from odoo_governed.errors import ErrorCode, GovernedError
from odoo_governed.server.app import build_server
from odoo_governed.server.bootstrap import build_admin_service, build_runtime

ADMIN_KEY = "ogk_test_root_admin_99"
MASTER_KEY = "test-master-key-0123456789"


def _settings(**overrides) -> Settings:
    base = {
        "APP_ENV": "sandbox",
        "EXPECTED_ODOO_DB": "odoo_sandbox",
        "DATA_EGRESS_POLICY": "local_only",
        "ADMIN_API_KEY": ADMIN_KEY,
    }
    base.update(overrides)
    return Settings(**base)


def _adapter() -> OdooAdapter:
    return OdooAdapter(
        FakeOdooTransport(
            {"ir.config_parameter": [{"value": "sandbox"}]},
            db="odoo_sandbox",
        )
    )


def _runtime(settings: Settings, egress_store=None, **kwargs):
    return build_runtime(
        settings,
        adapter=_adapter(),
        egress_config_store=egress_store,
        **kwargs,
    )


class _Client:
    """Wrapper: TestClient + CSRF helper."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.csrf = ""

    def login(self, key: str = ADMIN_KEY):
        r = self.client.post("/admin/api/login", json={"api_key": key})
        if r.status_code == 200:
            self.csrf = r.json()["csrf"]
        return r

    def post(self, path: str, body=None, csrf: str | None = "auto", **kw):
        headers = kw.pop("headers", {}) or {}
        if csrf == "auto":
            headers["x-ogov-csrf"] = self.csrf
        elif csrf:
            headers["x-ogov-csrf"] = csrf
        return self.client.post(path, json=body if body is not None else {}, headers=headers, **kw)

    def put(self, path: str, body=None, csrf: str | None = "auto", **kw):
        headers = kw.pop("headers", {}) or {}
        if csrf == "auto":
            headers["x-ogov-csrf"] = self.csrf
        elif csrf:
            headers["x-ogov-csrf"] = csrf
        return self.client.put(path, json=body if body is not None else {}, headers=headers, **kw)


@pytest.fixture
def admin_env():
    """(settings, runtime, service, TestClient wrapper) — entered context."""
    settings = _settings()
    egress_store = InMemoryEgressConfigStore()
    runtime = _runtime(settings, egress_store=egress_store)
    service = build_admin_service(runtime)
    mcp = build_server(settings, runtime.kernel, admin=service)
    app = mcp.streamable_http_app()
    client = TestClient(app, base_url="http://testserver")
    return settings, runtime, service, egress_store, _Client(client)


def _decision_counts(store) -> dict[str, int]:
    out: dict[str, int] = {}
    for e in store.entries:
        out[e.policy_decision] = out.get(e.policy_decision, 0) + 1
    return out


# =====================================================================
# crypto + session (unit)
# =====================================================================


def test_crypto_roundtrip_and_fail_closed() -> None:
    token = encrypt_secret(MASTER_KEY, "sk-or-v1-secret")
    assert token.startswith("gcm1.")
    assert "sk-or-v1-secret" not in token
    assert decrypt_secret(MASTER_KEY, token) == "sk-or-v1-secret"
    with pytest.raises(GovernedError):
        decrypt_secret("wrong-master", token)
    with pytest.raises(GovernedError):
        encrypt_secret("", "sk-or-v1-secret")
    assert mask_secret("sk-or-v1-abcdef0123456789").startswith("sk-or-")
    assert mask_secret("sk-or-v1-abcdef0123456789").endswith("6789")
    assert "v1-abcdef0" not in mask_secret("sk-or-v1-abcdef0123456789")


def test_session_sign_verify_and_expiry() -> None:
    token, payload = issue_session(ADMIN_KEY, ttl_s=60)
    got = verify_session(token, ADMIN_KEY)
    assert got is not None and got["csrf"] == payload["csrf"]
    # Tampered signature
    bad = token[:-2] + ("aa" if not token.endswith("aa") else "bb")
    assert verify_session(bad, ADMIN_KEY) is None
    # Wrong signing key
    assert verify_session(token, "other-key") is None
    # Expired
    assert verify_session(token, ADMIN_KEY, now=time.time() + 120) is None


# =====================================================================
# auth / sessions / CSRF / headers
# =====================================================================


def test_login_page_public_and_security_headers(admin_env) -> None:
    _s, _rt, _svc, _st, cli = admin_env
    with cli.client:
        r = cli.client.get("/admin/login")
        assert r.status_code == 200
        assert "login-form" in r.text
        for h in (
            "content-security-policy",
            "x-frame-options",
            "x-content-type-options",
            "referrer-policy",
        ):
            assert h in r.headers, h
        assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
        assert r.headers["x-frame-options"] == "DENY"
        assert r.headers["x-content-type-options"] == "nosniff"


def test_login_wrong_key_401_and_audited(admin_env) -> None:
    _s, rt, _svc, _st, cli = admin_env
    with cli.client:
        r = cli.login("wrong-key")
        assert r.status_code == 401
        admin_entries = [e for e in rt.audit_store.entries if e.tool_name == "admin_login"]
        assert len(admin_entries) == 1
        assert admin_entries[0].policy_decision == "DENY"
        assert admin_entries[0].tool_tier == "admin_control"


def test_login_success_sets_signed_cookie(admin_env) -> None:
    _s, _rt, _svc, _st, cli = admin_env
    with cli.client:
        r = cli.login()
        assert r.status_code == 200
        cookie = r.headers.get("set-cookie", "")
        assert "ogov_admin=" in cookie
        assert "HttpOnly" in cookie
        assert "samesite=strict" in cookie.lower()
        assert "Path=/admin" in cookie
        assert cli.csrf


def test_api_requires_session(admin_env) -> None:
    _s, _rt, _svc, _st, cli = admin_env
    with cli.client:
        r = cli.client.get("/admin/api/overview")
        assert r.status_code == 401
        r = cli.client.get("/admin/", follow_redirects=False)
        assert r.status_code in (302, 303, 307)
        assert "/admin/login" in r.headers["location"]


def test_api_key_via_url_query_rejected(admin_env) -> None:
    _s, _rt, _svc, _st, cli = admin_env
    with cli.client:
        r = cli.client.get(f"/admin/?api_key={ADMIN_KEY}")
        assert r.status_code == 400
        r = cli.client.post(f"/admin/api/login?api_key={ADMIN_KEY}", json={})
        assert r.status_code == 400
        r = cli.client.get(f"/admin/api/keys?key={ADMIN_KEY}")
        assert r.status_code == 400
        # Trang login + static asset cung cam key qua query
        r = cli.client.get(f"/admin/login?api_key={ADMIN_KEY}")
        assert r.status_code == 400
        r = cli.client.get(f"/admin/static/admin.css?key={ADMIN_KEY}")
        assert r.status_code == 400


def test_csrf_required_on_mutations(admin_env) -> None:
    _s, _rt, _svc, _st, cli = admin_env
    with cli.client:
        assert cli.login().status_code == 200
        body = {"flag_key": "GLOBAL_READ_ONLY", "is_enabled": True, "reason": "incident test"}
        assert cli.post("/admin/api/killswitch", body, csrf=None).status_code == 403
        assert cli.post("/admin/api/killswitch", body, csrf="bogus").status_code == 403
        r = cli.post("/admin/api/killswitch", body)
        assert r.status_code == 200
        # GET khong can CSRF
        assert cli.client.get("/admin/api/overview").status_code == 200


def test_foreign_origin_denied_on_mutation(admin_env) -> None:
    _s, _rt, _svc, _st, cli = admin_env
    with cli.client:
        assert cli.login().status_code == 200
        body = {"flag_key": "GLOBAL_READ_ONLY", "is_enabled": True, "reason": "incident test"}
        r = cli.post(
            "/admin/api/killswitch",
            body,
            headers={"Origin": "https://evil.example.com"},
        )
        assert r.status_code == 403


def test_login_rate_limited(admin_env) -> None:
    _s, _rt, _svc, _st, cli = admin_env
    with cli.client:
        codes = [cli.client.post("/admin/api/login", json={"api_key": "nope"}).status_code for _ in range(6)]
        assert codes.count(401) >= 5
        assert 429 in codes


def test_login_rate_limiter_sweeps_stale_ips() -> None:
    """_hits phai duoc don - IP cu khong tich luy vo han."""
    from odoo_governed.admin.http import _LOGIN_RATE_WINDOW_S, _LoginRateLimiter

    now = [1000.0]
    limiter = _LoginRateLimiter(clock=lambda: now[0])
    for i in range(20):
        assert limiter.allow(f"10.0.0.{i}")
    assert len(limiter._hits) == 20
    now[0] += _LOGIN_RATE_WINDOW_S + 1
    assert limiter.allow("10.1.0.1")
    assert len(limiter._hits) == 1


# =====================================================================
# 4-screen render + static assets
# =====================================================================


def test_admin_shell_renders_four_screens(admin_env) -> None:
    _s, _rt, _svc, _st, cli = admin_env
    with cli.client:
        assert cli.login().status_code == 200
        r = cli.client.get("/admin/")
        assert r.status_code == 200
        for sid in ("screen-overview", "screen-audit", "screen-keys", "screen-egress"):
            assert sid in r.text
        for nav in ("nav-overview", "nav-audit", "nav-keys", "nav-egress"):
            assert nav in r.text


def test_static_assets_served_and_guarded(admin_env) -> None:
    _s, _rt, _svc, _st, cli = admin_env
    with cli.client:
        # Login assets public
        assert cli.client.get("/admin/static/admin.css").status_code == 200
        assert cli.client.get("/admin/static/login.js").status_code == 200
        # App js requires session
        assert cli.client.get("/admin/static/admin.js").status_code == 401
        # Path traversal / unknown assets -> 404
        assert cli.client.get("/admin/static/..%2Fconfig.py").status_code == 404
        assert cli.client.get("/admin/static/../../pyproject.toml").status_code == 404
        assert cli.client.get("/admin/static/evil.js").status_code == 404


# =====================================================================
# kill switch
# =====================================================================


def test_killswitch_requires_reason_and_audits(admin_env) -> None:
    _s, rt, _svc, _st, cli = admin_env
    with cli.client:
        assert cli.login().status_code == 200
        r = cli.post(
            "/admin/api/killswitch",
            {"flag_key": "GLOBAL_READ_ONLY", "is_enabled": True, "reason": ""},
        )
        assert r.status_code == 400
        r = cli.post(
            "/admin/api/killswitch",
            {"flag_key": "GLOBAL_READ_ONLY", "is_enabled": True, "reason": "incident INC-1"},
        )
        assert r.status_code == 200
        states = {f.flag_key: f.is_enabled for f in rt.flag_store.list_all("sandbox")}
        assert states.get("GLOBAL_READ_ONLY") is True
        ks_entries = [e for e in rt.audit_store.entries if e.tool_name == "killswitch_update"]
        assert len(ks_entries) == 1
        assert ks_entries[0].tool_tier == "admin_control"
        assert ks_entries[0].caller_role == "admin"
        assert ks_entries[0].sanitized_args.get("reason") == "incident INC-1"


def test_killswitch_invalid_flag_400(admin_env) -> None:
    _s, _rt, _svc, _st, cli = admin_env
    with cli.client:
        assert cli.login().status_code == 200
        r = cli.post(
            "/admin/api/killswitch",
            {"flag_key": "NOPE", "is_enabled": True, "reason": "incident test"},
        )
        assert r.status_code == 400


# =====================================================================
# scoped API keys
# =====================================================================


def test_keys_plaintext_once_then_hash_only(admin_env) -> None:
    _s, _rt, _svc, _st, cli = admin_env
    with cli.client:
        assert cli.login().status_code == 200
        r = cli.post(
            "/admin/api/keys",
            {"caller_id": "cursor-sales-hn", "caller_role": "sales"},
        )
        assert r.status_code == 201
        data = r.json()["data"]
        assert data["plaintext_key"].startswith("ogk_")
        fp = data["key_sha256"][:12]

        r = cli.client.get("/admin/api/keys")
        assert r.status_code == 200
        keys = r.json()["data"]["keys"]
        assert len(keys) == 1
        k = keys[0]
        assert k["key_sha256_prefix"] == fp
        assert "plaintext" not in json.dumps(k).lower()
        assert data["plaintext_key"] not in json.dumps(k)


def test_key_revoke_and_audit(admin_env) -> None:
    _s, rt, _svc, _st, cli = admin_env
    with cli.client:
        assert cli.login().status_code == 200
        created = cli.post(
            "/admin/api/keys",
            {"caller_id": "cursor-fin-01", "caller_role": "finance"},
        ).json()["data"]
        r = cli.post(
            f"/admin/api/keys/{created['key_id']}/revoke",
            {"reason": "offboard"},
        )
        assert r.status_code == 200
        keys = cli.client.get("/admin/api/keys").json()["data"]["keys"]
        assert keys[0]["is_active"] is False
        tools = {e.tool_name for e in rt.audit_store.entries if e.tool_tier == "admin_control"}
        assert {"api_key_create", "api_key_revoke"} <= tools


def test_key_create_rejects_bad_role_and_caller(admin_env) -> None:
    _s, _rt, _svc, _st, cli = admin_env
    with cli.client:
        assert cli.login().status_code == 200
        assert cli.post("/admin/api/keys", {"caller_id": "x", "caller_role": "bogus"}).status_code == 400
        assert cli.post("/admin/api/keys", {"caller_id": "BAD ID", "caller_role": "sales"}).status_code == 400


def test_key_revoke_invalid_id_400(admin_env) -> None:
    _s, _rt, _svc, _st, cli = admin_env
    with cli.client:
        assert cli.login().status_code == 200
        r = cli.post("/admin/api/keys/not-a-uuid/revoke", {"reason": "bogus id"})
        assert r.status_code == 400


def test_pg_revoke_invalid_uuid_false_no_connect() -> None:
    """PostgresKeyStore tu choi key_id khong phai UUID truoc khi mo ket noi
    (key_id la cot UUID - string bat ky gay InvalidTextRepresentation -> 500)."""
    from odoo_governed.store.pg import PostgresKeyStore

    store = PostgresKeyStore("postgresql://invalid-host:1/db")
    assert store.revoke_key("not-a-uuid") is False


# =====================================================================
# egress config
# =====================================================================


def test_egress_get_masks_and_never_returns_plaintext(admin_env) -> None:
    _s, _rt, _svc, egress_store, cli = admin_env
    egress_store.put(
        EgressConfigRecord(
            env="sandbox",
            data_egress_policy="cloud_zdr",
            extractor_model="anthropic/claude-sonnet-4",
            openrouter_key_enc=encrypt_secret(MASTER_KEY, "sk-or-v1-abcdef0123456789"),
            openrouter_key_masked=mask_secret("sk-or-v1-abcdef0123456789"),
            openrouter_key_updated_at=datetime.now(UTC),
            updated_by="admin",
        )
    )
    with cli.client:
        assert cli.login().status_code == 200
        r = cli.client.get("/admin/api/egress-config")
        assert r.status_code == 200
        d = r.json()["data"]
        assert d["openrouter_key_masked"].endswith("6789")
        assert "abcdef" not in json.dumps(d)
        assert "sk-or-v1-abcdef0123456789" not in json.dumps(d)


def test_egress_put_fail_closed_without_master_key(admin_env) -> None:
    _s, _rt, _svc, egress_store, cli = admin_env
    with cli.client:
        assert cli.login().status_code == 200
        r = cli.put(
            "/admin/api/egress-config",
            {
                "data_egress_policy": "cloud_zdr",
                "extractor_model": "anthropic/claude-sonnet-4",
                "openrouter_api_key": "sk-or-v1-secret",
            },
        )
        assert r.status_code == 400
        assert "MASTER_KEY" in r.json()["error"]["message"]
        # Khong luu gi khi fail-closed
        assert egress_store.get("sandbox") is None


def test_egress_put_nonstring_openrouter_key_400(admin_env) -> None:
    """openrouter_api_key khong phai chuoi -> 400 (khong de encrypt no 500)."""
    _s, _rt, _svc, _st, cli = admin_env
    with cli.client:
        assert cli.login().status_code == 200
        for bad in (12345, {"k": "v"}, ["sk-or-v1"]):
            r = cli.put(
                "/admin/api/egress-config",
                {
                    "data_egress_policy": "cloud_zdr",
                    "extractor_model": "anthropic/claude-sonnet-4",
                    "openrouter_api_key": bad,
                },
            )
            assert r.status_code == 400, bad


def test_egress_put_encrypts_and_precedence() -> None:
    settings = _settings(ADMIN_MASTER_KEY=MASTER_KEY)
    egress_store = InMemoryEgressConfigStore()
    rt = _runtime(settings, egress_store=egress_store)
    service = build_admin_service(rt)

    out = service.put_egress_config(
        data_egress_policy="cloud_zdr",
        extractor_model="openai/gpt-4.1-mini",
        openrouter_api_key="sk-or-v1-topsecret1234",
    )
    stored = egress_store.get("sandbox")
    assert stored is not None
    assert stored.openrouter_key_enc and stored.openrouter_key_enc.startswith("gcm1.")
    assert "topsecret" not in stored.openrouter_key_enc
    # GET chi tra masked
    assert out["openrouter_key_masked"].endswith("1234")
    assert "topsecret" not in json.dumps(out)
    # Stored uu tien hon env
    eff = resolve_egress_config(settings, egress_store)
    assert eff.data_egress_policy == "cloud_zdr"
    assert eff.extractor_model == "openai/gpt-4.1-mini"
    assert resolve_openrouter_key(settings, egress_store) == "sk-or-v1-topsecret1234"
    # EgressFilter song duoc cap nhat
    rt.egress.assert_allowed("https://openrouter.ai/api/v1/chat/completions")


def test_zdr_blocked_when_local_only(admin_env) -> None:
    _s, rt, _svc, _st, cli = admin_env
    with cli.client:
        assert cli.login().status_code == 200
        r = cli.post("/admin/api/egress-config/test-zdr", {})
        assert r.status_code == 200
        d = r.json()["data"]
        assert d["ok"] is False
        assert "Blocked" in d["error"]
        zdr = [e for e in rt.audit_store.entries if e.tool_name == "egress_test_zdr"]
        assert zdr and zdr[0].policy_decision == "DENY"


def test_zdr_mock_transport_sends_no_erp_data() -> None:
    """test-zdr phai di qua EgressFilter, host allowlist cung, va payload
    chi gom ping - khong chua du lieu ERP nao."""
    settings = _settings(ADMIN_MASTER_KEY=MASTER_KEY)
    egress_store = InMemoryEgressConfigStore()
    rt = _runtime(settings, egress_store=egress_store)

    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = request.content.decode("utf-8")
        return httpx.Response(200, json={"choices": [{"message": {"content": "pong"}}]})

    service = AdminService(
        settings=settings,
        flag_store=rt.flag_store,
        audit_logger=rt.audit_logger,
        audit_reader=rt.audit_reader,
        key_store=rt.key_store,
        egress_config_store=egress_store,
        killswitch=rt.killswitch,
        egress=rt.egress,
        adapter=rt.adapter,
        policy=rt.policy,
        set_extractor=rt.handlers.set_extractor,
        zdr_transport=httpx.MockTransport(handler),
    )
    service.put_egress_config(
        data_egress_policy="cloud_zdr",
        extractor_model="anthropic/claude-sonnet-4",
        openrouter_api_key="sk-or-v1-fakefortest",
    )
    result = service.test_zdr()
    assert result["ok"] is True
    # Request di qua allowlist cung openrouter.ai
    assert captured["url"].startswith("https://openrouter.ai/")
    body = json.loads(str(captured["body"]))
    assert body["provider"] == {"zdr": True, "data_collection": "deny"}
    # Khong du lieu ERP: chi 1 message ping co dinh
    assert len(body["messages"]) == 1
    blob = json.dumps(body).lower()
    for erp in ("partner", "invoice", "odoo", "sale.order", "account.move", "vat"):
        assert erp not in blob


# =====================================================================
# sandbox reset (fail-closed)
# =====================================================================


def _service_for(settings: Settings, **overrides) -> AdminService:
    rt = _runtime(settings)
    return AdminService(
        settings=settings,
        flag_store=rt.flag_store,
        audit_logger=rt.audit_logger,
        audit_reader=rt.audit_reader,
        key_store=rt.key_store,
        egress_config_store=rt.egress_config_store,
        killswitch=rt.killswitch,
        egress=rt.egress,
        adapter=rt.adapter,
        policy=rt.policy,
        reset_fn=overrides.get("reset_fn", lambda s, odoo_env: 0),
    )


def test_sandbox_reset_403_on_prod() -> None:
    svc = _service_for(_settings(APP_ENV="prod", EXPECTED_ODOO_DB="odoo_prod"))
    with pytest.raises(GovernedError) as ei:
        svc.sandbox_reset()
    assert ei.value.code == ErrorCode.POLICY_VIOLATION


def test_sandbox_reset_403_when_prod_lock() -> None:
    svc = _service_for(_settings(PROD_LOCK=True))
    with pytest.raises(GovernedError) as ei:
        svc.sandbox_reset()
    assert ei.value.code == ErrorCode.POLICY_VIOLATION


def test_sandbox_reset_ok_on_sandbox_and_audited() -> None:
    settings = _settings()
    rt = _runtime(settings)
    svc = AdminService(
        settings=settings,
        flag_store=rt.flag_store,
        audit_logger=rt.audit_logger,
        audit_reader=rt.audit_reader,
        key_store=rt.key_store,
        egress_config_store=rt.egress_config_store,
        killswitch=rt.killswitch,
        egress=rt.egress,
        adapter=rt.adapter,
        policy=rt.policy,
        reset_fn=lambda s, odoo_env: 0,
    )
    out = svc.sandbox_reset()
    assert out["ok"] is True
    entries = [e for e in rt.audit_store.entries if e.tool_name == "sandbox_reset"]
    assert entries and entries[0].policy_decision == "ALLOW"


def test_sandbox_reset_denied_audited() -> None:
    settings = _settings(APP_ENV="prod", EXPECTED_ODOO_DB="odoo_prod")
    rt = _runtime(settings)
    svc = AdminService(
        settings=settings,
        flag_store=rt.flag_store,
        audit_logger=rt.audit_logger,
        audit_reader=rt.audit_reader,
        key_store=rt.key_store,
        egress_config_store=rt.egress_config_store,
        killswitch=rt.killswitch,
        egress=rt.egress,
        adapter=rt.adapter,
        policy=rt.policy,
        reset_fn=lambda s, odoo_env: 0,
    )
    with pytest.raises(GovernedError):
        svc.sandbox_reset()
    entries = [e for e in rt.audit_store.entries if e.tool_name == "sandbox_reset"]
    assert entries and entries[0].policy_decision == "DENY"


# =====================================================================
# audit viewer + export
# =====================================================================


def test_audit_listing_and_filters(admin_env) -> None:
    _s, _rt, _svc, _st, cli = admin_env
    with cli.client:
        assert cli.login().status_code == 200
        cli.post(
            "/admin/api/killswitch",
            {"flag_key": "GLOBAL_READ_ONLY", "is_enabled": True, "reason": "incident test"},
        )
        r = cli.client.get("/admin/api/audit-logs")
        assert r.status_code == 200
        data = r.json()["data"]
        assert data["total"] >= 2
        row = data["rows"][0]
        assert row["tool_tier"] == "admin_control"
        assert row["caller_role"] == "admin"
        # loc theo decision
        r = cli.client.get("/admin/api/audit-logs?decision=ALLOW")
        assert all(x["policy_decision"] == "ALLOW" for x in r.json()["data"]["rows"])
        # loc theo tool
        r = cli.client.get("/admin/api/audit-logs?tool_name=killswitch_update")
        assert r.json()["data"]["total"] == 1


def test_overview_env_value_contract() -> None:
    """API tra env='prod' (khong phai 'production') - JS env-pill dua vao day."""
    settings = _settings(APP_ENV="prod", EXPECTED_ODOO_DB="odoo_prod")
    rt = _runtime(settings)
    service = build_admin_service(rt)
    data = service.overview()
    assert data["env"] == "prod"
    assert data["prod_lock"] is False


def test_admin_js_env_pill_compares_prod() -> None:
    """Regression: admin.js phai so d.env === 'prod' (bug so 'production')."""
    from odoo_governed.admin.http import WEB_DIR

    js = (WEB_DIR / "admin.js").read_text(encoding="utf-8")
    assert 'd.env === "prod"' in js
    assert '=== "production"' not in js


def test_audit_export_returns_gzip(admin_env) -> None:
    _s, _rt, _svc, _st, cli = admin_env
    with cli.client:
        assert cli.login().status_code == 200
        now = datetime.now(UTC)
        r = cli.post(
            "/admin/api/audit-logs/export",
            {
                "from": "2020-01-01T00:00:00+00:00",
                "to": now.isoformat(),
            },
        )
        assert r.status_code == 200
        assert r.headers["content-type"] == "application/gzip"
        assert "attachment" in r.headers["content-disposition"]
        manifest = json.loads(r.headers["x-export-manifest"])
        assert manifest["row_count"] >= 1
        lines = gzip.decompress(r.content).decode("utf-8").strip().splitlines()
        assert len(lines) == manifest["row_count"]
        assert json.loads(lines[0])["tool_tier"] == "admin_control"


def test_admin_ops_redact_args(admin_env) -> None:
    """Args ghi audit khong chua plaintext key/secret."""
    settings = _settings(ADMIN_MASTER_KEY=MASTER_KEY)
    egress_store = InMemoryEgressConfigStore()
    rt = _runtime(settings, egress_store=egress_store)
    service = build_admin_service(rt)
    mcp = build_server(settings, rt.kernel, admin=service)
    app = mcp.streamable_http_app()
    client = TestClient(app, base_url="http://testserver")
    cli = _Client(client)
    with cli.client:
        assert cli.login().status_code == 200
        cli.put(
            "/admin/api/egress-config",
            {
                "data_egress_policy": "local_only",
                "extractor_model": "anthropic/claude-sonnet-4",
                "openrouter_api_key": "sk-or-v1-shouldneveleak",
            },
        )
    for e in rt.audit_store.entries:
        if e.tool_name == "egress_config_update":
            assert "shouldneveleak" not in json.dumps(e.sanitized_args)


# =====================================================================
# event-loop offload (blocking call khong treo /healthz)
# =====================================================================


async def test_healthz_answers_during_blocking_admin_call() -> None:
    """Admin handler phai offload blocking work sang threadpool: trong khi
    sandbox_reset con dang chay (blocking), /healthz van tra loi ngay."""
    settings = _settings()
    rt = _runtime(settings)
    started = threading.Event()
    release = threading.Event()

    def slow_reset(_s: Settings, _env: str | None) -> int:
        started.set()
        release.wait(timeout=10)
        return 0

    service = AdminService(
        settings=settings,
        flag_store=rt.flag_store,
        audit_logger=rt.audit_logger,
        audit_reader=rt.audit_reader,
        key_store=rt.key_store,
        egress_config_store=rt.egress_config_store,
        killswitch=rt.killswitch,
        egress=rt.egress,
        adapter=rt.adapter,
        policy=rt.policy,
        reset_fn=slow_reset,
    )
    mcp = build_server(settings, rt.kernel, admin=service)
    app = mcp.streamable_http_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        r = await client.post("/admin/api/login", json={"api_key": ADMIN_KEY})
        assert r.status_code == 200
        csrf = r.json()["csrf"]
        reset_task = asyncio.create_task(
            client.post(
                "/admin/api/sandbox/reset",
                json={},
                headers={"x-ogov-csrf": csrf},
            )
        )
        deadline = time.monotonic() + 5
        while not started.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert started.is_set(), "sandbox_reset chua bat dau"
        # Blocking call dang giu worker thread - event loop phai con tu do.
        health = await asyncio.wait_for(client.get("/healthz"), timeout=5)
        assert health.status_code == 200
        assert health.json()["status"] == "ok"
        release.set()
        r = await asyncio.wait_for(reset_task, timeout=5)
        assert r.status_code == 200
        assert r.json()["data"]["ok"] is True
