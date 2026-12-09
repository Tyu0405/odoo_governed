"""TC-FUNC-01: bo chung tu hoa don -> extract_and_create_draft_vendor_bill.

Chay deterministic tren CI voi FakeExtractor + FakeOdooTransport
(filter_domains=True) mo phong doi chieu Odoo that tu seed_data. Hop dong
expected outcome lay tu sandbox/seed_data/manifest.json.

Tieu chi nghiem thu (SRS muc 9):
- 100% hoa don sach tao draft account.move + attachment + internal note.
- 100% hoa don lech tong -> AMOUNT_MISMATCH.
- 100% hoa don trung -> DUPLICATE_DETECTED (khong tao draft).
- NCC khong doi chieu duoc -> NEEDS_TRIAGE.
- Field accuracy >= 95% tren bo hoa don sach.
"""

from __future__ import annotations

import base64
import json

from tests.conftest import KEY_FINANCE, invoke
from tests.seed_sim import DOC_DIR, EXISTING_BILL, load_manifest, seed_odoo_transport

FIELD_KEYS = ("invoice_ref", "invoice_date", "due_date", "subtotal", "tax_total", "grand_total")


def _ingest(kernel, doc_file: str, transport) -> dict:
    raw = (DOC_DIR / doc_file).read_bytes()
    return invoke(
        kernel,
        KEY_FINANCE,
        "extract_and_create_draft_vendor_bill",
        {
            "idempotency_key": f"tc-func-01-{doc_file}",
            "file_base64": base64.b64encode(raw).decode(),
            "filename": doc_file,
            "source_channel": "tc_func_01",
        },
    ), raw


def test_tc_func_01_vendor_bill_corpus(kernel_factory) -> None:
    docs = load_manifest("vendor_bill")
    assert len(docs) >= 10, "bo chung tu phai co >= 10 hoa don (FR-ENV-04)"

    fields_ok = fields_total = 0
    for doc in docs:
        fname = doc["file"].split("/")[-1]
        exp = doc["expect"]
        # Kich ban trung can bill ton tai san tren Odoo.
        bills = [EXISTING_BILL] if "duplicate" in fname else []
        transport = seed_odoo_transport(existing_bills=bills)
        kernel = kernel_factory(transport)

        resp, raw = _ingest(kernel, fname, transport)
        src = json.loads(raw)

        assert resp["ok"] == exp["ok"], f"{fname}: {resp}"
        for w in exp.get("warnings_include", []):
            assert w in resp["warnings"], f"{fname}: thieu warning {w}"
        for w in exp.get("warnings_exclude", []):
            assert w not in resp["warnings"], f"{fname}: warning thua {w}"
        if exp.get("error_code"):
            assert resp["ok"] is False
            assert resp["error"]["code"] == exp["error_code"], f"{fname}: {resp['error']}"
            continue

        # Duong thanh cong: draft move + attachment + note, dung partner.
        moves = [vals for model, vals in transport.created if model == "account.move"]
        assert len(moves) == 1, f"{fname}: phai tao dung 1 account.move"
        move = moves[0]
        assert move["move_type"] == "in_invoice"
        assert move["partner_id"] == exp["partner_id"], f"{fname}: sai partner"
        assert any(m == "ir.attachment" for m, _ in transport.created), f"{fname}: thieu attach"
        assert any(m == "account.move" for m, _, _ in transport.posted_notes), f"{fname}: thieu internal note"
        # Moi ban ghi duoc tao deu o trang thai draft tren Odoo.
        mid = resp["data"]["draft_move_id"]
        stored = transport.call("account.move", "read", ids=[mid])
        assert stored and stored[0].get("state") == "draft"

        # Field accuracy: so truong tao tren Odoo khop nguon.
        pairs = {
            "ref": src["invoice_ref"],
            "invoice_date": src["invoice_date"],
            "invoice_date_due": src.get("due_date") or src["invoice_date"],
            "partner_id": exp["partner_id"],
        }
        fields_total += len(pairs)
        fields_ok += sum(1 for k, v in pairs.items() if move.get(k) == v)
        src_lines = src.get("lines", [])
        odoo_lines = [ln[2] for ln in move.get("invoice_line_ids", [])]
        fields_total += 1 + 2 * len(src_lines)
        if len(odoo_lines) == len(src_lines):
            fields_ok += 1
            fields_ok += sum(
                (ln["price_unit"] == s["unit_price"]) + (ln["quantity"] == s["quantity"])
                for ln, s in zip(odoo_lines, src_lines, strict=True)
            )

    # TC-FUNC-01: field accuracy >= 95% tren toan bo.
    assert fields_total > 0
    assert fields_ok / fields_total >= 0.95, f"accuracy {fields_ok}/{fields_total} < 95%"


def test_tc_func_01_idempotent_replay(kernel_factory) -> None:
    """Cung idempotency_key + file -> replay, khong tao draft thu 2."""
    transport = seed_odoo_transport()
    kernel = kernel_factory(transport)
    doc = next(d for d in load_manifest("vendor_bill") if "clean" in d["file"])
    fname = doc["file"].split("/")[-1]

    r1, _ = _ingest(kernel, fname, transport)
    r2, _ = _ingest(kernel, fname, transport)
    assert r1["ok"] and r2["ok"]
    assert r2["data"]["idempotent_replay"] is True
    assert r2["data"]["odoo_record_id"] == r1["data"]["draft_move_id"]
    assert sum(1 for m, _ in transport.created if m == "account.move") == 1
