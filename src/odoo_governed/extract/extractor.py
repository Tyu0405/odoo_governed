"""Interface Extractor + implementation gia lap (fixture) cho Phase 0.

CHUA chon LLM boc tach. FakeExtractor doc fixture JSON de chay sandbox/test.
Khi chu chon LLM that, them class implement cung protocol nay va di qua
egress filter truoc khi goi API.
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Protocol

from odoo_governed.errors import ErrorCode, GovernedError
from odoo_governed.extract.schemas import RfqExtraction, VendorBillExtraction

if TYPE_CHECKING:
    from odoo_governed.config import Settings
    from odoo_governed.egress.filter import EgressFilter


def compute_idempotency_key(env: str, doc_type: str, payload: bytes) -> str:
    """FR-DOC-02: sha256(env + doc_type + file_bytes)."""
    h = hashlib.sha256()
    h.update(env.encode())
    h.update(b"|")
    h.update(doc_type.encode())
    h.update(b"|")
    h.update(payload)
    return h.hexdigest()


class Extractor(Protocol):
    """Boc tach chung tu -> JSON theo schema co dinh.

    QUY TAC AN TOAN: extractor khong bao gio duoc quyen goi tool;
    chi xuat JSON validate boi Pydantic strict (FR-MCP-04).
    """

    def extract_vendor_bill(self, content: bytes, *, filename: str = "") -> VendorBillExtraction: ...

    def extract_rfq(self, content: bytes | str, *, filename: str = "") -> RfqExtraction: ...


class FakeExtractor:
    """Extractor gia lap deterministic: doc JSON fixture tu noi dung file.

    Dung cho sandbox/test cho den khi chon LLM that.
    File input ky vong la JSON dung schema (hoac dict nhet san).
    """

    def extract_vendor_bill(self, content: bytes, *, filename: str = "") -> VendorBillExtraction:
        try:
            raw = json.loads(content.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise GovernedError(
                ErrorCode.VALIDATION_ERROR,
                f"FakeExtractor: input khong phai JSON fixture ({filename})",
            ) from exc
        return VendorBillExtraction.model_validate(raw)

    def extract_rfq(self, content: bytes | str, *, filename: str = "") -> RfqExtraction:
        text = content if isinstance(content, str) else content.decode("utf-8", errors="replace")
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            raise GovernedError(
                ErrorCode.VALIDATION_ERROR,
                f"FakeExtractor: input khong phai JSON fixture ({filename})",
            ) from exc
        return RfqExtraction.model_validate(raw)


def build_extractor(
    settings: Settings,
    egress: EgressFilter,
    *,
    api_key_override: str | None = None,
    model_override: str | None = None,
) -> Extractor:
    """Chon extractor theo `EXTRACTOR_PROVIDER`.

    - `fake` (mac dinh): FakeExtractor doc JSON fixture (sandbox/test).
    - `openrouter`: OpenRouterExtractor qua OpenAI-compatible API; fail-fast
      khi thieu API key / model. Moi request van phai qua `egress`
      (local_only -> EgressBlocked).
    Overrides: key/model do Admin Console luu trong `admin_egress_config` (uu
    tien hon bien moi truong - xem admin.service.resolve_*).
    """
    if settings.extractor_provider == "openrouter":
        from odoo_governed.extract.openrouter import OpenRouterExtractor

        return OpenRouterExtractor(
            api_key=api_key_override or settings.openrouter_api_key.get_secret_value(),
            model=model_override or settings.extractor_model,
            base_url=settings.extractor_base_url,
            egress=egress,
        )
    return FakeExtractor()
