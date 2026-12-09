"""Cau hinh ung dung bang pydantic-settings (FR-ENV).

Nguyen tac:
- KHONG co gia tri mac dinh nao tro vao prod that.
- Moi response deu gan nhan `env` va `trace_id` (FR-ENV-02).
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

EnvName = Literal["prod", "sandbox"]
EgressPolicy = Literal["local_only", "cloud_zdr"]
ExtractorProvider = Literal["fake", "openrouter"]


class Settings(BaseSettings):
    """Bien moi truong cua service. Doc tu .env / environment."""

    model_config = SettingsConfigDict(
        env_file=(".env", "deploy/.env.sandbox"), extra="ignore", populate_by_name=True
    )

    # --- Moi truong (FR-ENV-01) ---
    app_env: EnvName = Field(default="sandbox", alias="APP_ENV")
    expected_odoo_db: str = Field(default="", alias="EXPECTED_ODOO_DB")
    data_egress_policy: EgressPolicy = Field(default="local_only", alias="DATA_EGRESS_POLICY")
    prod_lock: bool = Field(default=False, alias="PROD_LOCK")

    # --- Service PostgreSQL (pgvector + audit + control) ---
    database_url: str = Field(default="", alias="DATABASE_URL")
    # Tai khoan chi-SELECT cho `odoo-gov audit export`; fallback DATABASE_URL.
    audit_export_database_url: str = Field(default="", alias="AUDIT_EXPORT_DATABASE_URL")

    # --- Odoo JSON-2 API (service user, least-privilege) ---
    odoo_base_url: str = Field(default="", alias="ODOO_BASE_URL")
    odoo_api_mode: Literal["json2", "legacy"] = Field(default="json2", alias="ODOO_API_MODE")
    odoo_service_api_key: str = Field(default="", alias="ODOO_SERVICE_API_KEY")

    # --- Profile ket noi `odoo_nh` (pf_* tools, key per-user) ---
    # Kenh chinh: HTTPS public. SSH tunnel 127.0.0.1:8069 chi la du phong
    # (chi can cau hinh URL). De trong -> moi tool pf_* tu choi (fail-closed).
    odoo_nh_base_url: str = Field(default="", alias="ODOO_NH_BASE_URL")
    odoo_nh_fallback_url: str = Field(default="http://127.0.0.1:8069", alias="ODOO_NH_FALLBACK_URL")
    # DB Odoo cua profile odoo_nh; de trong -> dung EXPECTED_ODOO_DB.
    odoo_nh_db: str = Field(default="", alias="ODOO_NH_DB")

    # --- MCP server ---
    mcp_transport: Literal["stdio", "streamable-http"] = Field(default="stdio", alias="MCP_TRANSPORT")
    mcp_host: str = Field(default="127.0.0.1", alias="MCP_HOST")
    mcp_port: int = Field(default=8000, alias="MCP_PORT")
    mcp_stdio_api_key: str = Field(default="", alias="MCP_STDIO_API_KEY")
    # Key server-to-server cho /admin/api/* (Bearer); SecretStr de khong lo
    # qua repr/log. Rong -> /admin/api/* tra 503 (fail-closed).
    admin_api_key: SecretStr = Field(default=SecretStr(""), alias="ADMIN_API_KEY")
    # Master key ma hoa (AES-256-GCM) secret admin ghi vao DB - KHONG bao gio
    # luu plaintext. Thieu no -> Admin Console tu choi luu key (fail-closed).
    admin_master_key: SecretStr = Field(default=SecretStr(""), alias="ADMIN_MASTER_KEY")

    # --- Guardrails ---
    rate_limit_tier0_rpm: int = Field(default=60, alias="RATE_LIMIT_TIER0_RPM")
    rate_limit_tier1_rpm: int = Field(default=15, alias="RATE_LIMIT_TIER1_RPM")
    # Rate limit tho o transport HTTP (per client IP, chi endpoint /mcp).
    http_rate_limit_rpm: int = Field(default=240, alias="HTTP_RATE_LIMIT_RPM")
    max_document_bytes: int = Field(default=15 * 1024 * 1024, alias="MAX_DOCUMENT_BYTES")
    high_value_threshold: float = Field(default=50_000_000.0, alias="HIGH_VALUE_THRESHOLD")
    kill_switch_cache_ttl: float = Field(default=2.0, alias="KILL_SWITCH_CACHE_TTL")
    # Job ingestion ket o PROCESSING qua so giay nay (request cu chet giua
    # chung) thi request sau duoc reclaim nguyen tu (NFR-02).
    job_stale_processing_s: float = Field(default=300.0, alias="JOB_STALE_PROCESSING_S")

    # --- LLM extractor (Phase 2) ---
    extractor_provider: ExtractorProvider = Field(default="fake", alias="EXTRACTOR_PROVIDER")
    openrouter_api_key: SecretStr = Field(default=SecretStr(""), alias="OPENROUTER_API_KEY")
    extractor_base_url: str = Field(default="https://openrouter.ai/api/v1", alias="EXTRACTOR_BASE_URL")
    extractor_model: str = Field(default="", alias="EXTRACTOR_MODEL")

    # --- Agent chat LangGraph (P4-2) ---
    # Model chat OpenAI-compatible tro OpenRouter; model lay tu AGENT_MODEL,
    # fallback extractor_model cua egress config. Chi hoat dong khi
    # DATA_EGRESS_POLICY=cloud_zdr + co key; local_only -> chat bao chua bat.
    agent_model: str = Field(default="", alias="AGENT_MODEL")
    agent_base_url: str = Field(default="https://openrouter.ai/api/v1", alias="AGENT_BASE_URL")
    # Tuoi tho session trang chat (cookie ogov_chat) va the xac nhan HITL.
    chat_session_ttl_s: float = Field(default=8 * 3600.0, alias="CHAT_SESSION_TTL_S")
    chat_confirm_ttl_s: int = Field(default=300, alias="CHAT_CONFIRM_TTL_S")

    # --- RAG ---
    rag_min_similarity: float = Field(default=0.35, alias="RAG_MIN_SIMILARITY")
    embedding_dim: int = Field(default=1024, alias="EMBEDDING_DIM")
    embedding_model: str = Field(default="deterministic-fake", alias="EMBEDDING_MODEL")
    embedding_cache_dir: str = Field(default="", alias="EMBEDDING_CACHE_DIR")

    def validate_startup(self) -> list[str]:
        """Tra ve danh sach loi cau hinh thieu truoc khi serve."""
        problems: list[str] = []
        if not self.expected_odoo_db:
            problems.append("EXPECTED_ODOO_DB chua duoc cau hinh")
        if self.app_env == "prod" and not self.prod_lock:
            problems.append("APP_ENV=prod bat buoc PROD_LOCK=true de khoa script demo")
        if self.extractor_provider == "openrouter":
            if not self.openrouter_api_key.get_secret_value():
                problems.append("EXTRACTOR_PROVIDER=openrouter bat buoc OPENROUTER_API_KEY")
            if not self.extractor_model:
                problems.append("EXTRACTOR_PROVIDER=openrouter bat buoc EXTRACTOR_MODEL")
            if self.data_egress_policy == "cloud_zdr":
                from urllib.parse import urlparse

                from odoo_governed.extract.openrouter import EGRESS_ALLOWED_HOSTS

                host = (urlparse(self.extractor_base_url).hostname or "").lower()
                if host not in EGRESS_ALLOWED_HOSTS:
                    problems.append(
                        f"EXTRACTOR_BASE_URL host '{host}' khong nam trong egress "
                        "allowlist cloud_zdr (chi openrouter.ai) - bi chan fail-closed"
                    )
        return problems


def get_settings() -> Settings:
    """Doc settings tu moi truong (moi lan goi doc lai de test de dang)."""
    return Settings()
