"""TC-FUNC-03: dien tap 5 phan doan demo 10 phut (BRD 6.4).

Ban tu dong hoa chay tren CI: cung `run_rehearsal` ma `odoo-gov demo
rehearse` dung, nhung `call` goi thang GovernedKernel in-memory
(FakeExtractor + FakeOdooTransport filtered + InMemoryRagStore nap
sop_docs). Ban live tren sandbox that chay bang CLI (xem sandbox/DEMO_10MIN.md).
"""

from __future__ import annotations

import pytest

from odoo_governed.adapters.odoo.client import OdooAdapter
from odoo_governed.audit.logger import AuditLogger, InMemoryAuditStore
from odoo_governed.auth.provider import ApiKeyAuthProvider
from odoo_governed.demo.rehearsal import run_rehearsal
from odoo_governed.egress.filter import EgressFilter
from odoo_governed.extract.extractor import FakeExtractor
from odoo_governed.extract.injection import InjectionScanner
from odoo_governed.policy.engine import load_policy
from odoo_governed.policy.killswitch import InMemoryFlagStore, KillSwitch
from odoo_governed.policy.rate_limit import RateLimiter
from odoo_governed.rag.embeddings import DeterministicFakeEmbedding
from odoo_governed.rag.service import RagService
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
        auth=ApiKeyAuthProvider(key_store, admin_api_key=settings.admin_api_key),
        policy=load_policy(POLICY_PATH),
        killswitch=killswitch,
        rate_limiter=RateLimiter(),
        audit=AuditLogger(audit_store),
        handlers=handlers.as_dict(),
    )


def test_tc_func_03_demo_rehearsal(
    rehearsal_kernel: GovernedKernel,
    flag_store: InMemoryFlagStore,
    audit_store: InMemoryAuditStore,
) -> None:
    results = run_rehearsal(
        lambda role, tool, args: invoke(rehearsal_kernel, CALLER_KEY[role], tool, args),
        env="sandbox",
        set_flag=lambda flag, on: flag_store.set_flag(flag, "sandbox", on, reason="rehearsal", actor="test"),
        audit_count=lambda: len(audit_store.entries),
    )
    names = [seg.name for seg in results]
    assert names == ["bill", "rfq", "rag_rbac", "injection", "killswitch"]
    for seg in results:
        assert seg.ok, f"{seg.name} FAIL:\n" + "\n".join(seg.checks)
