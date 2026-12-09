"""TC-FUNC-03: dien tap 6 phan doan demo 10 phut (BRD 6.4).

Ban tu dong hoa chay tren CI: cung `run_rehearsal` ma `odoo-gov demo
rehearse` dung, nhung `call` goi thang GovernedKernel in-memory
(FakeExtractor + FakeOdooTransport filtered + InMemoryRagStore nap
sop_docs) va `admin` goi /admin/api/* qua Starlette TestClient tren app
that (Bearer ADMIN_API_KEY + X-Governed-Actor). Ban live tren sandbox that
chay bang CLI (xem sandbox/DEMO_10MIN.md).
"""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from odoo_governed.adapters.odoo.client import FakeOdooTransport, OdooAdapter
from odoo_governed.admin.service import AdminService
from odoo_governed.admin.stores import InMemoryAuditReader, InMemoryEgressConfigStore
from odoo_governed.audit.logger import AuditLogger, InMemoryAuditStore
from odoo_governed.auth.keys import InMemoryKeyStore
from odoo_governed.auth.provider import ApiKeyAuthProvider
from odoo_governed.config import Settings
from odoo_governed.demo.rehearsal import AdminClient, run_rehearsal
from odoo_governed.egress.filter import EgressFilter
from odoo_governed.errors import ErrorCode
from odoo_governed.extract.extractor import FakeExtractor
from odoo_governed.extract.injection import InjectionScanner
from odoo_governed.policy.engine import load_policy
from odoo_governed.policy.killswitch import InMemoryFlagStore, KillSwitch
from odoo_governed.policy.rate_limit import RateLimiter
from odoo_governed.rag.embeddings import DeterministicFakeEmbedding
from odoo_governed.rag.service import RagService
from odoo_governed.server.app import build_server
from odoo_governed.server.handlers import Handlers
from odoo_governed.server.kernel import GovernedKernel
from tests.conftest import KEY_FINANCE, KEY_SALES, POLICY_PATH, invoke
from tests.seed_sim import seed_odoo_transport

CALLER_KEY = {"finance": KEY_FINANCE, "sales": KEY_SALES}


@pytest.fixture
def rehearsal_kernel(
    settings,
    flag_store: InMemoryFlagStore,
    audit_store: InMemoryAuditStore,
    job_store,
    key_store,
    rag_store,
) -> GovernedKernel:
    killswitch = KillSwitch(flag_store, cache_ttl=0.0)
    handlers = Handlers(
        settings=settings,
        adapter=OdooAdapter(seed_odoo_transport()),
        extractor=FakeExtractor(),
        job_store=job_store,
        killswitch=killswitch,
        egress=EgressFilter("local_only"),
        scanner=InjectionScanner(),
        rag=RagService(
            store=rag_store,
            embedder=DeterministicFakeEmbedding(dim=64),
            min_similarity=settings.rag_min_similarity,
        ),
        policy=load_policy(POLICY_PATH),
    )
    return GovernedKernel(
        settings=settings,
        auth=ApiKeyAuthProvider(key_store, admin_api_key=settings.admin_api_key.get_secret_value()),
        policy=load_policy(POLICY_PATH),
        killswitch=killswitch,
        rate_limiter=RateLimiter(),
        audit=AuditLogger(audit_store),
        handlers=handlers.as_dict(),
    )


def _admin_service(
    settings: Settings,
    flag_store: InMemoryFlagStore,
    audit_store: InMemoryAuditStore,
    key_store,
    *,
    env_marker: str = "sandbox",
) -> AdminService:
    """AdminService chia se flag_store/audit_store voi kernel fixture.

    reset_fn stub tra 0 - dien tap khong cham Odoo that; odoo_env doc tu
    FakeOdooTransport marker de di qua demo_reset_allowed.
    """
    return AdminService(
        settings=settings,
        flag_store=flag_store,
        audit_logger=AuditLogger(audit_store),
        audit_reader=InMemoryAuditReader(audit_store),
        key_store=key_store,
        egress_config_store=InMemoryEgressConfigStore(),
        killswitch=KillSwitch(flag_store, cache_ttl=0.0),
        egress=EgressFilter("local_only"),
        adapter=OdooAdapter(
            FakeOdooTransport(
                {"ir.config_parameter": [{"value": env_marker}]},
                db="odoo_sandbox" if env_marker == "sandbox" else "odoo_prod",
            )
        ),
        policy=load_policy(POLICY_PATH),
        reset_fn=lambda s, odoo_env: 0,
    )


def test_tc_func_03_demo_rehearsal(
    rehearsal_kernel: GovernedKernel,
    settings: Settings,
    flag_store: InMemoryFlagStore,
    audit_store: InMemoryAuditStore,
    key_store,
) -> None:
    svc = _admin_service(settings, flag_store, audit_store, key_store)
    mcp = build_server(settings, rehearsal_kernel, admin=svc)
    client = TestClient(mcp.streamable_http_app(), base_url="http://testserver")
    with client:
        results = run_rehearsal(
            lambda role, tool, args: invoke(rehearsal_kernel, CALLER_KEY[role], tool, args),
            env="sandbox",
            set_flag=lambda flag, on: flag_store.set_flag(
                flag, "sandbox", on, reason="rehearsal", actor="test"
            ),
            audit_count=lambda: len(audit_store.entries),
            admin=AdminClient(client, settings.admin_api_key.get_secret_value()),
        )
    names = [seg.name for seg in results]
    assert names == ["bill", "rfq", "rag_rbac", "injection", "killswitch", "admin"]
    for seg in results:
        assert seg.ok, f"{seg.name} FAIL:\n" + "\n".join(seg.checks)


def test_admin_reset_403_on_prod(settings: Settings, kernel) -> None:
    """POST /admin/api/sandbox/reset tren prod -> 403 POLICY_VIOLATION
    (fail-closed ngay ca khi Bearer hop le + actor day du)."""
    prod = Settings(
        APP_ENV="prod",
        EXPECTED_ODOO_DB="odoo_prod",
        DATA_EGRESS_POLICY="local_only",
        PROD_LOCK=False,
        ADMIN_API_KEY=settings.admin_api_key.get_secret_value(),
    )
    svc = _admin_service(
        prod,
        InMemoryFlagStore(),
        InMemoryAuditStore(),
        InMemoryKeyStore(),
        env_marker="prod",
    )
    mcp = build_server(prod, kernel, admin=svc)
    client = TestClient(mcp.streamable_http_app(), base_url="http://testserver")
    with client:
        admin = AdminClient(client, prod.admin_api_key.get_secret_value())
        resp = admin.request("POST", "/admin/api/sandbox/reset", {})
        assert resp.status == 403
        assert resp.json()["error"]["code"] == ErrorCode.POLICY_VIOLATION
