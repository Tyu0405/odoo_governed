"""Tiep nhan hoa don (anh/text) user gui trong chat -> DE XUAT giao dich.

Quy tac:
- Noi dung hoa don la du lieu KHONG TIN CAY: scan InjectionScanner + boc
  <untrusted_document> truoc khi dua vao prompt LLM (FR-MCP-04).
- Extractor san co chi xuat JSON validate Pydantic - khong co quyen goi tool.
- Ket qua CHI LA de xuat (suggested args cho pf_add_transaction); lenh ghi
  that van phai qua interrupt() + xac nhan user nhu moi tool ghi khac.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from odoo_governed.extract.extractor import Extractor
from odoo_governed.extract.injection import InjectionScanner, wrap_untrusted

_MAX_DOC_CHARS = 8000


@dataclass(frozen=True)
class ReceiptInput:
    """Hoa don user dinh kem trong 1 luot chat."""

    content: bytes
    filename: str = "receipt"


@dataclass(frozen=True)
class ReceiptProposal:
    """Ket qua xu ly hoa don - chi la de xuat, chua he ghi."""

    filename: str
    extraction: dict[str, Any]
    suggested_args: dict[str, Any]
    injection_flags: tuple[str, ...] = field(default_factory=tuple)
    wrapped_text: str = ""
    warnings: tuple[str, ...] = field(default_factory=tuple)


def prepare_receipt(
    receipt: ReceiptInput,
    *,
    extractor: Extractor,
    scanner: InjectionScanner,
) -> ReceiptProposal:
    """Scan injection + boc tach hoa don -> de xuat tham so pf_add_transaction.

    Nem GovernedError neu extractor fail (caller chuyen thanh cau tra loi loi
    than thien). Khong bao gio goi tool ghi o day.
    """
    raw_text = receipt.content.decode("utf-8", errors="replace")
    flags = tuple(scanner.scan(raw_text))
    wrapped = wrap_untrusted(raw_text[:_MAX_DOC_CHARS])

    bill = extractor.extract_vendor_bill(receipt.content, filename=receipt.filename)
    extraction = bill.model_dump()
    vendor = bill.vendor_name or "nha cung cap"
    suggested = {
        "tx_type": "expense",
        "amount": bill.grand_total,
        "tx_date": bill.invoice_date,
        "note": f"Hoa don {vendor} {bill.invoice_ref}".strip()[:500],
    }
    warnings: list[str] = list(flags)
    if not bill.lines:
        warnings.append("LOW_CONFIDENCE")
    return ReceiptProposal(
        filename=receipt.filename,
        extraction=extraction,
        suggested_args=suggested,
        injection_flags=flags,
        wrapped_text=wrapped,
        warnings=tuple(warnings),
    )
