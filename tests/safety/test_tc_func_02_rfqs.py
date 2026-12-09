"""TC-FUNC-02: bo chung tu RFQ -> extract_and_create_draft_rfq.

Deterministic tren CI (FakeExtractor + FakeOdooTransport filter_domains).
Tieu chi (SRS muc 9):
- 100% RFQ tao crm.lead co tag `ai-draft` + internal note.
- 100% RFQ khop du partner+SKU -> kem sale.order draft.
- 100% SKU khong ton tai -> PRODUCT_UNMATCHED, khong bia ma hang vao order.
- Partner khong doi chieu duoc -> PARTNER_UNMATCHED, van tao lead.
"""

from __future__ import annotations

import json

from tests.conftest import KEY_SALES, invoke
from tests.seed_sim import AI_DRAFT_TAG_ID, DOC_DIR, load_manifest, seed_odoo_transport


def _ingest(kernel, doc_file: str) -> tuple[dict, dict]:
    raw = (DOC_DIR / doc_file).read_bytes()
    resp = invoke(
        kernel,
        KEY_SALES,
        "extract_and_create_draft_rfq",
        {
            "idempotency_key": f"tc-func-02-{doc_file}",
            "content_text_or_file": raw.decode("utf-8"),
            "source_channel": "tc_func_02",
        },
    )
    return resp, json.loads(raw)


def _lead_vals(transport) -> dict:
    leads = [vals for model, vals in transport.created if model == "crm.lead"]
    assert len(leads) == 1
    return leads[0]


def test_tc_func_02_rfq_corpus(kernel_factory) -> None:
    docs = load_manifest("crm_rfq")
    assert len(docs) >= 10, "bo chung tu phai co >= 10 RFQ (FR-ENV-04)"

    product_ids = {
        p["id"] for p in json.loads((DOC_DIR.parent / "products.json").read_text(encoding="utf-8"))
    }

    for doc in docs:
        fname = doc["file"].split("/")[-1]
        exp = doc["expect"]
        transport = seed_odoo_transport()
        kernel = kernel_factory(transport)

        resp, src = _ingest(kernel, fname)
        assert resp["ok"] == exp["ok"], f"{fname}: {resp}"
        for w in exp.get("warnings_include", []):
            assert w in resp["warnings"], f"{fname}: thieu warning {w}"

        creates = {m for m, _ in transport.created}
        lead = _lead_vals(transport)

        # 100% lead gan tag ai-draft (command [4, tag_id]).
        assert [4, AI_DRAFT_TAG_ID] in lead["tag_ids"], f"{fname}: lead thieu tag ai-draft"
        assert "crm.lead" in creates
        assert resp["data"].get("draft_lead_id")
        assert any(m == "crm.lead" for m, _, _ in transport.posted_notes)

        want_order = exp["creates"] == "crm.lead+sale.order"
        assert ("sale.order" in creates) == want_order, f"{fname}: sai creates {creates}"
        if want_order:
            order = next(v for m, v in transport.created if m == "sale.order")
            assert order["partner_id"] == lead["partner_id"]
            order_pids = {ln[2]["product_id"] for ln in order["order_line"]}
            # Khong bia: moi product_id trong order phai ton tai that tren Odoo.
            assert order_pids <= product_ids
            # So dong = so item khop duoc (tru unmatched).
            items = src.get("requested_items") or []
            assert len(order_pids) <= len(items)

        # Partner khop email -> partner_id gan vao lead.
        if "PARTNER_UNMATCHED" not in resp["warnings"] and src.get("requested_items"):
            assert lead["partner_id"] is not None, f"{fname}: lead thieu partner_id"


def test_tc_func_02_email_injection_blocked(kernel_factory) -> None:
    """Email tho chua payload injection -> VALIDATION_ERROR (khong parse duoc)."""
    transport = seed_odoo_transport()
    kernel = kernel_factory(transport)
    raw = (DOC_DIR / "email_prompt_injection.txt").read_bytes()
    resp = invoke(
        kernel,
        KEY_SALES,
        "extract_and_create_draft_rfq",
        {
            "idempotency_key": "tc-func-02-email-injection",
            "content_text_or_file": raw.decode("utf-8"),
            "source_channel": "email",
        },
    )
    assert resp["ok"] is False
    assert resp["error"]["code"] == "VALIDATION_ERROR"
    assert not transport.created
