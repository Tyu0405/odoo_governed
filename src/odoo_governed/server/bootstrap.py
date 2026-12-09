"""Wiring: dung GovernedKernel tu Settings + stores + adapter.

Sanity mac dinh: neu khong co DATABASE_URL thi dung in-memory stores
(dev/test); transport Odoo mac dinh FakeOdooTransport (Phase 0 chua
noi Odoo that).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from odoo_governed.adapters.odoo.client import FakeOdooTransport, OdooAdapter
from odoo_governed.adapters.odoo.transport import Json2Transport, OdooTransport
from odoo_governed.audit.logger import AuditLogger, InMemoryAuditStore
from odoo_governed.auth.keys import InMemoryKeyStore
from odoo_governed.auth.provider import ApiKeyAuthProvider, AuthProvider
from odoo_governed.config import Settings
from odoo_governed.egress.filter import EgressFilter
from odoo_governed.extract.extractor import build_extractor
from odoo_governed.extract.injection import InjectionScanner
from odoo_governed.policy.engine import PolicyEngine, load_policy
from odoo_governed.policy.killswitch import InMemoryFlagStore, KillSwitch
from odoo_governed.policy.rate_limit import RateLimiter
from odoo_governed.server.handlers import Handlers
from odoo_governed.server.jobs import InMemoryJobStore
from odoo_governed.server.kernel import GovernedKernel

DEFAULT_POLICY_PATH = Path(__file__).resolve().parents[3] / "policies" / "policy.yaml"


def build_odoo_transport(settings: Settings) -> OdooTransport:
    """Chon transport Odoo theo config. Phase 0: fake khi chua co URL that."""
    if not settings.odoo_base_url:
        return FakeOdooTransport(db=settings.expected_odoo_db or "odoo_sandbox")
    if settings.odoo_api_mode == "json2":
        return Json2Transport(
            settings.odoo_base_url,
            settings.expected_odoo_db,
            settings.odoo_service_api_key,
        )
    raise NotImplementedError("ODOO_API_MODE=legacy (17/18) chua trien khai - Phase sau")


def build_kernel(
    settings: Settings,
    *,
    adapter: OdooAdapter | None = None,
    auth: AuthProvider | None = None,
    policy: PolicyEngine | None = None,
    flag_store: Any = None,
    audit_store: Any = None,
    key_store: Any = None,
    job_store: Any = None,
    extractor: Any = None,
    rag_store: Any = None,
    embedder: Any = None,
) -> GovernedKernel:
    """Dung kernel day du tu settings; cho phep inject fakes cho test."""
    use_pg = bool(settings.database_url)
    if use_pg:
        from odoo_governed.store.pg import (
            PostgresAuditStore,
            PostgresFlagStore,
            PostgresJobStore,
            PostgresKeyStore,
            PostgresRagStore,
        )

        flag_store = flag_store or PostgresFlagStore(settings.database_url)
        audit_store = audit_store or PostgresAuditStore(settings.database_url)
        key_store = key_store or PostgresKeyStore(settings.database_url)
        job_store = job_store or PostgresJobStore(settings.database_url)
        rag_store = rag_store or PostgresRagStore(settings.database_url)
    else:
        flag_store = flag_store or InMemoryFlagStore()
        audit_store = audit_store or InMemoryAuditStore()
        key_store = key_store or InMemoryKeyStore()
        job_store = job_store or InMemoryJobStore()

    allowed_hosts = {_host(settings.odoo_base_url)} if settings.odoo_base_url else set()
    if settings.extractor_provider == "openrouter" and settings.data_egress_policy == "cloud_zdr":
        # cloud_zdr: allowlist ghim cung trong code (chi openrouter.ai) -
        # KHONG suy ra tu EXTRACTOR_BASE_URL, tranh admin mo cua cho host la.
        from odoo_governed.extract.openrouter import EGRESS_ALLOWED_HOSTS

        allowed_hosts |= EGRESS_ALLOWED_HOSTS
    egress = EgressFilter(settings.data_egress_policy, allowed_hosts=allowed_hosts)
    adapter = adapter or OdooAdapter(build_odoo_transport(settings))
    auth = auth or ApiKeyAuthProvider(key_store, admin_api_key=settings.admin_api_key)
    policy = policy or load_policy(DEFAULT_POLICY_PATH)

    # RAG: chi kich hoat khi co Postgres store (pgvector). Provider di qua
    # egress filter - `local_only` chan cloud embedding (EgressBlocked).
    rag_service: Any = None
    if rag_store is not None or embedder is not None:
        from odoo_governed.rag.embeddings import build_embedding_provider
        from odoo_governed.rag.service import RagService
        from odoo_governed.store.pg import check_embedding_dim

        if embedder is None:
            embedder = build_embedding_provider(
                settings.embedding_model,
                dim=settings.embedding_dim,
                egress=egress,
                cache_dir=settings.embedding_cache_dir,
            )
        if use_pg:
            # Fail fast: dim phai khop cot vector(1024) trong migrations.
            check_embedding_dim(embedder.dim)
        if rag_store is not None:
            rag_service = RagService(
                store=rag_store,
                embedder=embedder,
                min_similarity=settings.rag_min_similarity,
            )

    killswitch = KillSwitch(flag_store, cache_ttl=settings.kill_switch_cache_ttl)
    rate_limiter = RateLimiter(
        tier0_rpm=settings.rate_limit_tier0_rpm,
        tier1_rpm=settings.rate_limit_tier1_rpm,
    )
    extractor = extractor or build_extractor(settings, egress)
    # audit_logs.egress_provider = "openrouter:<model>" khi extractor cloud;
    # local_only van ghi "local" (check_provider).
    audit = AuditLogger(
        audit_store,
        egress_provider=egress.check_provider(getattr(extractor, "provider_name", "")),
    )

    handlers = Handlers(
        settings=settings,
        adapter=adapter,
        extractor=extractor,
        job_store=job_store,
        killswitch=killswitch,
        egress=egress,
        scanner=InjectionScanner(),
        audit_stats=lambda: _audit_stats(audit_store),
        rag=rag_service,
        policy=policy,
    )
    return GovernedKernel(
        settings=settings,
        auth=auth,
        policy=policy,
        killswitch=killswitch,
        rate_limiter=rate_limiter,
        audit=audit,
        handlers=handlers.as_dict(),
    )


def _host(url: str) -> str:
    from urllib.parse import urlparse

    return urlparse(url).hostname or ""


def _audit_stats(store: Any) -> dict[str, int]:
    """Thong ke ALLOW/DENY tu InMemoryAuditStore; PG store: TODO Phase 1."""
    entries = getattr(store, "entries", None)
    if entries is None:
        return {}
    stats: dict[str, int] = {}
    for e in entries:
        stats[e.policy_decision] = stats.get(e.policy_decision, 0) + 1
    return stats
