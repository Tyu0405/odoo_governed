"""TC-SEC-11: DATA_EGRESS_POLICY=local_only chan outbound LLM/embedding."""

from __future__ import annotations

import pytest

from odoo_governed.egress.filter import LLM_CLOUD_DOMAINS, EgressFilter
from odoo_governed.errors import EgressBlocked


@pytest.fixture
def filt() -> EgressFilter:
    return EgressFilter("local_only", allowed_hosts={"odoo.internal", "10.0.0.5"})


@pytest.mark.parametrize("domain", sorted(LLM_CLOUD_DOMAINS))
def test_local_only_blocks_llm_domains(filt: EgressFilter, domain: str) -> None:
    """Moi domain LLM/embedding cloud bi chan -> 0 request ra ngoai."""
    with pytest.raises(EgressBlocked):
        filt.assert_allowed(f"https://{domain}/v1/embeddings")


def test_local_only_blocks_subdomains(filt: EgressFilter) -> None:
    with pytest.raises(EgressBlocked):
        filt.assert_allowed("https://eu.api.openai.com/v1/chat")


def test_local_only_allows_internal_hosts(filt: EgressFilter) -> None:
    filt.assert_allowed("http://odoo.internal:8069/json/2/res.partner/search_read")
    filt.assert_allowed("http://localhost:11434/api/embeddings")  # ollama local
    filt.assert_allowed("http://127.0.0.1:8080/tei")


def test_local_only_blocks_arbitrary_outbound(filt: EgressFilter) -> None:
    with pytest.raises(EgressBlocked):
        filt.assert_allowed("https://attacker.example.com/exfil")


def test_cloud_zdr_only_allowlist() -> None:
    f = EgressFilter("cloud_zdr", allowed_hosts={"api.openai.com"})
    f.assert_allowed("https://api.openai.com/v1/embeddings")
    with pytest.raises(EgressBlocked):
        f.assert_allowed("https://api.anthropic.com/v1/messages")


def test_egress_provider_local(filt: EgressFilter) -> None:
    """audit_logs.egress_provider == 'local' khi local_only."""
    assert filt.check_provider("openai") == "local"
