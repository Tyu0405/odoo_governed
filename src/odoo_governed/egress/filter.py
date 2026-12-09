"""Egress Filter: kiem soat du lieu di ra ngoai (TC-SEC-11).

- `local_only`: chan moi outbound toi domain LLM/embedding cloud
  (OpenAI, Anthropic, Gemini, Azure OpenAI, Cohere, Mistral...).
- `cloud_zdr`: chi cho phep endpoint ZDR da khai bao trong allowlist.

Moi outbound phai di qua assert_allowed() truoc khi thuc hien.
"""

from __future__ import annotations

from urllib.parse import urlparse

from odoo_governed.errors import EgressBlocked

# Domain LLM/embedding cloud bi chan tuyet doi o local_only
LLM_CLOUD_DOMAINS: frozenset[str] = frozenset(
    {
        "api.openai.com",
        "api.anthropic.com",
        "generativelanguage.googleapis.com",
        "openai.azure.com",
        "api.cohere.com",
        "api.mistral.ai",
        "api-inference.huggingface.co",
        "api.together.xyz",
        "api.groq.com",
        "api.perplexity.ai",
        "api.deepseek.com",
        "openrouter.ai",
    }
)

# Host noi bo duoc phep (Odoo, local embedder, DB) - luon cho qua
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})  # noqa: S104


class EgressFilter:
    """Kiem soat outbound theo DATA_EGRESS_POLICY."""

    def __init__(self, policy: str = "local_only", *, allowed_hosts: set[str] | None = None) -> None:
        self.policy = policy
        self._fixed_hosts = set(allowed_hosts or set())
        self._allowed_hosts = self._fixed_hosts | _LOCAL_HOSTS

    def set_policy(self, policy: str, *, extra_hosts: set[str] | None = None) -> None:
        """Doi policy luc runtime (Admin Console). `extra_hosts` bo sung vao
        allowlist (vd host ZDR khi chuyen sang cloud_zdr) - khong lam giam
        tap host co dinh da khai bao luc bootstrap."""
        self.policy = policy
        self._allowed_hosts = self._fixed_hosts | _LOCAL_HOSTS | set(extra_hosts or set())

    def _host_of(self, url: str) -> str:
        return (urlparse(url).hostname or "").lower()

    def is_llm_domain(self, url: str) -> bool:
        host = self._host_of(url)
        return any(host == d or host.endswith("." + d) for d in LLM_CLOUD_DOMAINS)

    def assert_allowed(self, url: str, *, provider: str = "") -> None:
        """Raise EgressBlocked neu URL bi cam boi policy hien hanh."""
        host = self._host_of(url)
        if self.policy == "local_only" and self.is_llm_domain(url):
            # local_only chan cung 100% outbound toi LLM/embedding cloud -
            # ke ca khi domain bi them nham vao allowlist (TC-SEC-11).
            raise EgressBlocked(url, self.policy)
        if host in self._allowed_hosts:
            return
        if self.policy == "local_only":
            raise EgressBlocked(url, self.policy)
        if self.policy == "cloud_zdr":
            # cloud_zdr: chan mac dinh, chi allowlist ZDR duoc khai bao.
            if host not in self._allowed_hosts:
                raise EgressBlocked(url, self.policy)
            return
        raise EgressBlocked(url, f"unknown:{self.policy}")

    def check_provider(self, provider: str) -> str:
        """Tra ve provider hieu luc cho audit (local khi local_only)."""
        if self.policy == "local_only":
            return "local"
        return provider or "local"
