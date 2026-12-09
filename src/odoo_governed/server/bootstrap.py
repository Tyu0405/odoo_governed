"""Wiring: dung GovernedKernel tu Settings + stores + adapter.

Sanity mac dinh: neu khong co DATABASE_URL thi dung in-memory stores
(dev/test); transport Odoo mac dinh FakeOdooTransport (Phase 0 chua
noi Odoo that).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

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

if TYPE_CHECKING:
    from odoo_governed.admin.service import AdminService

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


@dataclass
class Runtime:
    """Toan bo thanh phan runtime de serve() gan Admin Console + kernel."""

    settings: Settings
    kernel: GovernedKernel
    adapter: OdooAdapter
    egress: EgressFilter
    killswitch: KillSwitch
    flag_store: Any
    audit_store: Any
    key_store: Any
    job_store: Any
    audit_logger: AuditLogger
    audit_reader: Any
    egress_config_store: Any
    handlers: Handlers
    policy: PolicyEngine
    credential_store: Any
    pf_resolver: Any
    pf_idem_store: Any = None
    extractor: Any = None
    embedder: Any = None


def build_runtime(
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
    egress_config_store: Any = None,
    credential_store: Any = None,
    pf_resolver: Any = None,
    pf_idem_store: Any = None,
) -> Runtime:
    """Dung day du runtime tu settings; cho phep inject fakes cho test."""
    audit_reader: Any
    use_pg = bool(settings.database_url)
    if use_pg:
        from odoo_governed.store.pg import (
            PostgresAuditReader,
            PostgresAuditStore,
            PostgresEgressConfigStore,
            PostgresFlagStore,
            PostgresJobStore,
            PostgresKeyStore,
            PostgresPfIdempotencyStore,
            PostgresRagStore,
            PostgresUserCredentialStore,
        )

        flag_store = flag_store or PostgresFlagStore(settings.database_url)
        audit_store = audit_store or PostgresAuditStore(settings.database_url)
        key_store = key_store or PostgresKeyStore(settings.database_url)
        job_store = job_store or PostgresJobStore(settings.database_url)
        rag_store = rag_store or PostgresRagStore(settings.database_url)
        audit_reader = PostgresAuditReader(settings.database_url)
        egress_config_store = egress_config_store or PostgresEgressConfigStore(settings.database_url)
        credential_store = credential_store or PostgresUserCredentialStore(settings.database_url)
        if pf_idem_store is None:
            pf_idem_store = PostgresPfIdempotencyStore(settings.database_url)
    else:
        from odoo_governed.admin.stores import (
            InMemoryAuditReader,
            InMemoryEgressConfigStore,
        )
        from odoo_governed.auth.odoo_credentials import InMemoryUserCredentialStore

        flag_store = flag_store or InMemoryFlagStore()
        audit_store = audit_store or InMemoryAuditStore()
        key_store = key_store or InMemoryKeyStore()
        job_store = job_store or InMemoryJobStore()
        audit_reader = InMemoryAuditReader(audit_store)
        egress_config_store = egress_config_store or InMemoryEgressConfigStore()
        credential_store = credential_store or InMemoryUserCredentialStore()
        if pf_idem_store is None:
            from odoo_governed.server.idempotency import InMemoryPfWriteIdempotencyStore

            pf_idem_store = InMemoryPfWriteIdempotencyStore()

    # Cau hinh egress do admin luu DB UU TIEN hon env (bootstrap fallback).
    from odoo_governed.admin.service import resolve_egress_config

    eff_policy = resolve_egress_config(settings, egress_config_store).data_egress_policy

    allowed_hosts = {_host(settings.odoo_base_url)} if settings.odoo_base_url else set()
    if settings.extractor_provider == "openrouter" and eff_policy == "cloud_zdr":
        # cloud_zdr: allowlist ghim cung trong code (chi openrouter.ai) -
        # KHONG suy ra tu EXTRACTOR_BASE_URL, tranh admin mo cua cho host la.
        from odoo_governed.extract.openrouter import EGRESS_ALLOWED_HOSTS

        allowed_hosts |= EGRESS_ALLOWED_HOSTS
    egress = EgressFilter(eff_policy, allowed_hosts=allowed_hosts)
    adapter = adapter or OdooAdapter(build_odoo_transport(settings))
    auth = auth or ApiKeyAuthProvider(key_store, admin_api_key=settings.admin_api_key.get_secret_value())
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
    if pf_resolver is None:
        pf_resolver = _build_pf_resolver(settings, credential_store)
    rate_limiter = RateLimiter(
        tier0_rpm=settings.rate_limit_tier0_rpm,
        tier1_rpm=settings.rate_limit_tier1_rpm,
    )
    # Thu tu key/model extractor: stored (admin_egress_config, giai ma bang
    # ADMIN_MASTER_KEY) > bien moi truong (OPENROUTER_API_KEY/EXTRACTOR_MODEL).
    from odoo_governed.admin.service import resolve_openrouter_key

    extractor = extractor or build_extractor(
        settings,
        egress,
        api_key_override=(
            resolve_openrouter_key(settings, egress_config_store) or None
            if settings.extractor_provider == "openrouter"
            else None
        ),
        model_override=(resolve_egress_config(settings, egress_config_store).extractor_model or None),
    )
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
        pf_resolver=pf_resolver,
        pf_idem_store=pf_idem_store,
    )
    kernel = GovernedKernel(
        settings=settings,
        auth=auth,
        policy=policy,
        killswitch=killswitch,
        rate_limiter=rate_limiter,
        audit=audit,
        handlers=handlers.as_dict(),
    )
    return Runtime(
        settings=settings,
        kernel=kernel,
        adapter=adapter,
        egress=egress,
        killswitch=killswitch,
        flag_store=flag_store,
        audit_store=audit_store,
        key_store=key_store,
        job_store=job_store,
        audit_logger=audit,
        audit_reader=audit_reader,
        egress_config_store=egress_config_store,
        handlers=handlers,
        policy=policy,
        credential_store=credential_store,
        pf_resolver=pf_resolver,
        pf_idem_store=pf_idem_store,
        extractor=extractor,
        embedder=embedder,
    )


def _build_pf_resolver(settings: Settings, credential_store: Any) -> Any:
    """PfCredentialResolver chi khi ODOO_NH_BASE_URL duoc cau hinh; rong -> None
    (handlers fail-closed ngay tai _pf_session).
    """
    if not settings.odoo_nh_base_url:
        return None
    from odoo_governed.adapters.odoo.pf_client import PfCredentialResolver

    db = settings.odoo_nh_db or settings.expected_odoo_db

    def _factory(api_key: str) -> OdooTransport:
        return Json2Transport(
            settings.odoo_nh_base_url,
            db,
            api_key,
            fallback_base_url=settings.odoo_nh_fallback_url,
        )

    return PfCredentialResolver(
        store=credential_store,
        master_key=lambda: settings.admin_master_key.get_secret_value(),
        transport_factory=_factory,
        cache_ttl_s=3.0,
    )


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
    credential_store: Any = None,
    pf_resolver: Any = None,
) -> GovernedKernel:
    """Dung kernel day du tu settings; cho phep inject fakes cho test."""
    return build_runtime(
        settings,
        adapter=adapter,
        auth=auth,
        policy=policy,
        flag_store=flag_store,
        audit_store=audit_store,
        key_store=key_store,
        job_store=job_store,
        extractor=extractor,
        rag_store=rag_store,
        embedder=embedder,
        credential_store=credential_store,
        pf_resolver=pf_resolver,
    ).kernel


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


def build_admin_service(runtime: Runtime) -> AdminService:
    """Dung AdminService tren cac thanh phan chia se voi kernel.

    Kill switch update ghi thang vao flag_store kernel dung (hieu luc <=5s);
    egress config PUT doi policy tren EgressFilter song va rebuild extractor
    khi EXTRACTOR_PROVIDER=openrouter.
    """
    from odoo_governed.admin.service import AdminService

    return AdminService(
        settings=runtime.settings,
        flag_store=runtime.flag_store,
        audit_logger=runtime.audit_logger,
        audit_reader=runtime.audit_reader,
        key_store=runtime.key_store,
        egress_config_store=runtime.egress_config_store,
        killswitch=runtime.killswitch,
        egress=runtime.egress,
        adapter=runtime.adapter,
        policy=runtime.policy,
        set_extractor=runtime.handlers.set_extractor,
        credential_store=runtime.credential_store,
        pf_resolver=runtime.pf_resolver,
    )


@dataclass
class AgentBundle:
    """Thanh phan trang chat + agent LangGraph gan vao FastMCP app."""

    service: Any  # AgentService
    sessions: Any  # ChatSessionManager
    checkpointer: Any  # PostgresSaver | InMemorySaver
    _checkpointer_cm: Any = None  # giu context manager de dong khi thoat


def build_agent_service(
    runtime: Runtime,
    *,
    gateway_factory: Any = None,
    model_factory: Any = None,
    embedder: Any = None,
    tx_store: Any = None,
    thread_store: Any = None,
    session_store: Any = None,
    checkpointer: Any = None,
    clock: Any = None,
) -> AgentBundle:
    """Dung AgentService + ChatSessionManager tren runtime chia se.

    - checkpointer: PostgresSaver trong DB odoo_governed khi co DATABASE_URL,
      fallback InMemorySaver (dev/test).
    - gateway_factory: mac dinh MCP client streamable-http toi chinh server
      nay (http://{MCP_HOST}:{MCP_PORT}); test inject
      AgentService.kernel_gateway_factory(runtime.kernel).
    - ChatSessionManager can ADMIN_MASTER_KEY de ma hoa scoped key - thieu
      key -> GovernedError (fail-closed, khong mount /chat).
    """
    from odoo_governed.agent.rag import InMemoryPfTxEmbeddingStore
    from odoo_governed.agent.service import AgentService, InMemoryChatThreadStore
    from odoo_governed.agent.sessions import ChatSessionManager, InMemoryChatSessionStore
    from odoo_governed.extract.injection import InjectionScanner

    settings = runtime.settings
    cm: Any = None
    if checkpointer is None:
        if settings.database_url:
            from langgraph.checkpoint.postgres import PostgresSaver

            from odoo_governed.db.migrate import ensure_checkpointer

            ensure_checkpointer(settings.database_url)
            cm = PostgresSaver.from_conn_string(settings.database_url)
            checkpointer = cm.__enter__()
        else:
            from langgraph.checkpoint.memory import InMemorySaver

            checkpointer = InMemorySaver()

    if tx_store is None or thread_store is None or session_store is None:
        if settings.database_url:
            from odoo_governed.store.pg import (
                PostgresChatSessionStore,
                PostgresChatThreadStore,
                PostgresPfTxEmbeddingStore,
            )

            tx_store = tx_store or PostgresPfTxEmbeddingStore(settings.database_url)
            thread_store = thread_store or PostgresChatThreadStore(settings.database_url)
            session_store = session_store or PostgresChatSessionStore(settings.database_url)
        else:
            tx_store = tx_store or InMemoryPfTxEmbeddingStore()
            thread_store = thread_store or InMemoryChatThreadStore()
            session_store = session_store or InMemoryChatSessionStore()

    embedder = embedder or runtime.embedder
    if embedder is None:
        from odoo_governed.rag.embeddings import build_embedding_provider

        embedder = build_embedding_provider(
            settings.embedding_model,
            dim=settings.embedding_dim,
            egress=runtime.egress,
            cache_dir=settings.embedding_cache_dir,
        )
        if settings.database_url:
            from odoo_governed.store.pg import check_embedding_dim

            check_embedding_dim(embedder.dim)

    if gateway_factory is None:
        from odoo_governed.agent.tools import McpHttpGateway

        base = f"http://{settings.mcp_host}:{settings.mcp_port}"

        def _mk(scoped_key: str) -> Any:
            return McpHttpGateway(base, scoped_key)

        gateway_factory = _mk

    sessions = ChatSessionManager(
        store=session_store,
        master_key=settings.admin_master_key.get_secret_value(),
        ttl_s=int(settings.chat_session_ttl_s),
        clock=clock,
    )
    service = AgentService(
        settings=settings,
        audit_logger=runtime.audit_logger,
        egress_config_store=runtime.egress_config_store,
        egress=runtime.egress,
        extractor=runtime.extractor,
        scanner=InjectionScanner(),
        embedder=embedder,
        tx_store=tx_store,
        thread_store=thread_store,
        checkpointer=checkpointer,
        key_store=runtime.key_store,
        gateway_factory=gateway_factory,
        model_factory=model_factory,
        confirm_ttl_s=settings.chat_confirm_ttl_s,
        clock=clock,
    )
    return AgentBundle(
        service=service,
        sessions=sessions,
        checkpointer=checkpointer,
        _checkpointer_cm=cm,
    )
