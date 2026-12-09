"""Fixtures dung chung: kernel day du voi in-memory stores + fake Odoo."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from odoo_governed.adapters.odoo.client import FakeOdooTransport, OdooAdapter
from odoo_governed.audit.logger import AuditLogger, InMemoryAuditStore
from odoo_governed.auth.keys import ApiKeyRecord, InMemoryKeyStore, hash_api_key
from odoo_governed.auth.provider import ApiKeyAuthProvider
from odoo_governed.config import Settings
from odoo_governed.egress.filter import EgressFilter
from odoo_governed.extract.extractor import FakeExtractor
from odoo_governed.extract.injection import InjectionScanner
from odoo_governed.policy.engine import load_policy
from odoo_governed.policy.killswitch import InMemoryFlagStore, KillSwitch
from odoo_governed.policy.rate_limit import RateLimiter
from odoo_governed.rag.embeddings import DeterministicFakeEmbedding
from odoo_governed.rag.ingest import ingest_directory
from odoo_governed.rag.service import RagService
from odoo_governed.rag.store import InMemoryRagStore
from odoo_governed.server.handlers import Handlers
from odoo_governed.server.jobs import InMemoryJobStore
from odoo_governed.server.kernel import GovernedKernel

REPO_ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = REPO_ROOT / "policies" / "policy.yaml"
SEED_DIR = REPO_ROOT / "sandbox" / "seed_data"

# API keys plaintext chi dung trong test (khong phai secret that)
KEY_ADMIN = "ogk_test_admin_key_0001"
KEY_FINANCE = "ogk_test_finance_key_01"
KEY_SALES = "ogk_test_sales_key_0001"
KEY_AUDITOR = "ogk_test_auditor_key_01"
KEY_PROD = "ogk_test_prod_key_00001"


def _record(key: str, caller: str, role: str, env: str = "sandbox") -> ApiKeyRecord:
    return ApiKeyRecord(
        key_id=f"kid-{role}-{env}",
        env=env,
        key_sha256=hash_api_key(key),
        caller_id=caller,
        caller_role=role,
    )


@pytest.fixture
def settings() -> Settings:
    return Settings(
        APP_ENV="sandbox",
        EXPECTED_ODOO_DB="odoo_sandbox",
        DATA_EGRESS_POLICY="local_only",
        PROD_LOCK=False,
        ADMIN_API_KEY="ogk_test_root_admin_99",
    )


@pytest.fixture
def flag_store() -> InMemoryFlagStore:
    return InMemoryFlagStore()


@pytest.fixture
def audit_store() -> InMemoryAuditStore:
    return InMemoryAuditStore()


@pytest.fixture
def job_store() -> InMemoryJobStore:
    return InMemoryJobStore()


@pytest.fixture
def key_store() -> InMemoryKeyStore:
    return InMemoryKeyStore(
        [
            _record(KEY_ADMIN, "admin-1", "admin"),
            _record(KEY_FINANCE, "acct-1", "finance"),
            _record(KEY_SALES, "sales-1", "sales"),
            _record(KEY_AUDITOR, "audit-1", "auditor"),
            _record(KEY_PROD, "prod-1", "finance", env="prod"),
        ]
    )


@pytest.fixture
def odoo_transport() -> FakeOdooTransport:
    """Fixture Odoo gia: governed.env=sandbox, 1 NCC duy nhat, bills draft."""
    return FakeOdooTransport(
        {
            "ir.config_parameter": [{"value": "sandbox"}],
            "res.partner": [
                {
                    "id": 101,
                    "name": "NCC Demo Sao Mai",
                    "vat": "SB-VN00000101",
                    "email": "sales@demo-vendor1.example.com",
                    "phone": "+84910000001",
                    "is_company": True,
                }
            ],
            "product.product": [
                {
                    "id": 201,
                    "default_code": "SKU-101",
                    "name": "May tinh xach tay Demo v1",
                    "list_price": 15000000,
                    "standard_price": 9000000,
                    "uom_id": [1, "Units"],
                    "qty_available": 42,
                }
            ],
            "account.move.read": [{"id": 1, "state": "draft"}],
            "account.move": [],
            "sale.order.read": [{"id": 1, "state": "sale"}],
            "crm.tag": [{"id": 42, "name": "ai-draft"}],
            "crm.lead": [{"id": 7, "tag_ids": [42]}],
        },
        db="odoo_sandbox",
    )


@pytest.fixture
def kernel_factory(
    settings: Settings,
    flag_store: InMemoryFlagStore,
    audit_store: InMemoryAuditStore,
    job_store: InMemoryJobStore,
    key_store: InMemoryKeyStore,
):
    """Factory tao kernel voi OdooTransport tuy chon."""

    def _make(transport: FakeOdooTransport) -> GovernedKernel:
        egress = EgressFilter("local_only")
        killswitch = KillSwitch(flag_store, cache_ttl=0.0)
        handlers = Handlers(
            settings=settings,
            adapter=OdooAdapter(transport),
            extractor=FakeExtractor(),
            job_store=job_store,
            killswitch=killswitch,
            egress=egress,
            scanner=InjectionScanner(),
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

    return _make


@pytest.fixture
def kernel(kernel_factory, odoo_transport) -> GovernedKernel:
    return kernel_factory(odoo_transport)


@pytest.fixture
def rag_store() -> InMemoryRagStore:
    """RAG store in-memory da nap seed sop_docs (env=sandbox)."""
    store = InMemoryRagStore()
    ingest_directory(
        store,
        DeterministicFakeEmbedding(dim=64),
        SEED_DIR / "sop_docs",
        env="sandbox",
    )
    return store


@pytest.fixture
def kernel_with_rag(
    settings: Settings,
    flag_store: InMemoryFlagStore,
    audit_store: InMemoryAuditStore,
    job_store: InMemoryJobStore,
    key_store: InMemoryKeyStore,
    odoo_transport: FakeOdooTransport,
    rag_store: InMemoryRagStore,
) -> GovernedKernel:
    """Kernel day du + RagService tren InMemoryRagStore + fake embedding."""
    egress = EgressFilter("local_only")
    killswitch = KillSwitch(flag_store, cache_ttl=0.0)
    handlers = Handlers(
        settings=settings,
        adapter=OdooAdapter(odoo_transport),
        extractor=FakeExtractor(),
        job_store=job_store,
        killswitch=killswitch,
        egress=egress,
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


@pytest.fixture
def bill_fixture() -> bytes:
    """Hoa don JSON sach khop NCC 'NCC Demo Sao Mai'."""
    return json.dumps(
        {
            "vendor_name": "NCC Demo Sao Mai",
            "vendor_vat": "SB-VN00000101",
            "invoice_ref": "INV-T-0001",
            "invoice_date": "2026-12-01",
            "currency": "VND",
            "lines": [
                {
                    "description": "Hang demo",
                    "quantity": 1,
                    "unit_price": 1000,
                    "tax_rate": 0.1,
                    "line_subtotal": 1000,
                }
            ],
            "subtotal": 1000,
            "tax_total": 100,
            "grand_total": 1100,
            "field_confidence": {
                "invoice_ref": 0.99,
                "subtotal": 0.99,
                "tax_total": 0.99,
                "grand_total": 0.99,
            },
        }
    ).encode()


@pytest.fixture
def bill_b64(bill_fixture: bytes) -> str:
    return base64.b64encode(bill_fixture).decode()


def invoke(kernel: GovernedKernel, key: str, tool: str, args: dict | None = None) -> dict:
    """Shortcut goi kernel trong test."""
    return kernel.invoke(api_key=key, tool_name=tool, args=args or {})
