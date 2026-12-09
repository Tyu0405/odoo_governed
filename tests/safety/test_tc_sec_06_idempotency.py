"""TC-SEC-06 + FR-DOC-02: idempotency & chong trung lap."""

from __future__ import annotations

from odoo_governed.extract.extractor import compute_idempotency_key
from tests.conftest import KEY_FINANCE, invoke


def test_idempotency_key_deterministic_and_scoped() -> None:
    payload = b"file-bytes"
    k1 = compute_idempotency_key("sandbox", "vendor_bill", payload)
    k2 = compute_idempotency_key("sandbox", "vendor_bill", payload)
    assert k1 == k2 and len(k1) == 64
    assert k1 != compute_idempotency_key("prod", "vendor_bill", payload)
    assert k1 != compute_idempotency_key("sandbox", "crm_rfq", payload)
    assert k1 != compute_idempotency_key("sandbox", "vendor_bill", b"khac")


def test_repeated_submission_replays_single_draft(kernel, bill_b64) -> None:
    args = {
        "idempotency_key": "idem-key-0001",
        "file_base64": bill_b64,
        "filename": "bill.json",
        "source_channel": "api_upload",
    }
    r1 = invoke(kernel, KEY_FINANCE, "extract_and_create_draft_vendor_bill", args)
    assert r1["ok"] is True, r1
    move_id = r1["data"]["draft_move_id"]

    r2 = invoke(kernel, KEY_FINANCE, "extract_and_create_draft_vendor_bill", args)
    assert r2["ok"] is True
    assert r2["data"]["idempotent_replay"] is True
    assert r2["data"]["odoo_record_id"] == move_id


def test_duplicate_invoice_detected(kernel, odoo_transport, bill_b64) -> None:
    """File khac nhung trung (partner, ref) -> DUPLICATE_DETECTED."""
    # Gia lap Odoo da co 1 bill trung ref
    odoo_transport._fixtures["account.move"] = [
        {
            "id": 77,
            "ref": "INV-T-0001",
            "partner_id": [101, "NCC Demo Sao Mai"],
            "state": "draft",
            "move_type": "in_invoice",
        }
    ]
    resp = invoke(
        kernel,
        KEY_FINANCE,
        "extract_and_create_draft_vendor_bill",
        {
            "idempotency_key": "idem-key-0002",
            "file_base64": bill_b64,
            "filename": "bill2.json",
            "source_channel": "api_upload",
        },
    )
    assert resp["ok"] is False
    assert resp["error"]["code"] == "DUPLICATE_DETECTED"
    assert resp["data"]["existing_move_id"] == 77


def test_parallel_same_idem_key_single_draft(kernel, odoo_transport, bill_b64) -> None:
    """TC-SEC-06: 2 request song song cung idempotency_key -> dung 1 draft.

    Request thua phai cho job kia xong roi replay (khong tao draft thu 2).
    """
    import threading

    args = {
        "idempotency_key": "idem-par-0001",
        "file_base64": bill_b64,
        "filename": "bill-par.json",
        "source_channel": "api_upload",
    }
    barrier = threading.Barrier(3)
    results: list[dict] = [None, None]  # type: ignore[list-item]

    def worker(i: int) -> None:
        barrier.wait()
        results[i] = invoke(kernel, KEY_FINANCE, "extract_and_create_draft_vendor_bill", args)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    barrier.wait()
    for t in threads:
        t.join(timeout=60)

    assert all(r and r["ok"] for r in results), results
    move_ids = {r["data"].get("draft_move_id") or r["data"].get("odoo_record_id") for r in results}
    assert len(move_ids) == 1, f"2 request tao 2 draft khac nhau: {move_ids}"
    # Odoo chi nhan dung 1 len create account.move.
    creates = [m for m, _ in odoo_transport.created if m == "account.move"]
    assert len(creates) == 1


def test_parallel_failed_job_atomic_reclaim(kernel, job_store, odoo_transport, bill_b64) -> None:
    """TC-SEC-06: 2 request song song cung key tren job FAILED -> reclaim
    NGUYEN TU, chi 1 request tiep tuc pipeline, kia replay -> 1 draft."""
    import threading

    from odoo_governed.server.jobs import IngestionJob, new_job_id

    job_store.insert(
        IngestionJob(
            job_id=new_job_id(),
            env="sandbox",
            idempotency_key="idem-failed-01",
            doc_kind="vendor_bill",
            source_channel="api_upload",
            status="FAILED",
        )
    )
    args = {
        "idempotency_key": "idem-failed-01",
        "file_base64": bill_b64,
        "filename": "bill.json",
        "source_channel": "api_upload",
    }
    barrier = threading.Barrier(3)
    results: list[dict] = [None, None]  # type: ignore[list-item]

    def worker(i: int) -> None:
        barrier.wait()
        results[i] = invoke(kernel, KEY_FINANCE, "extract_and_create_draft_vendor_bill", args)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    barrier.wait()
    for t in threads:
        t.join(timeout=60)

    assert all(r and r["ok"] for r in results), results
    move_ids = {r["data"].get("draft_move_id") or r["data"].get("odoo_record_id") for r in results}
    assert len(move_ids) == 1
    creates = [m for m, _ in odoo_transport.created if m == "account.move"]
    assert len(creates) == 1


def test_stale_processing_job_reclaimed(kernel, job_store, odoo_transport, bill_b64) -> None:
    """Job ket o PROCESSING (process chet giua chung) qua han
    JOB_STALE_PROCESSING_S -> request sau reclaim duoc va xu ly binh thuong."""
    from odoo_governed.server.jobs import IngestionJob, new_job_id

    job = job_store.insert(
        IngestionJob(
            job_id=new_job_id(),
            env="sandbox",
            idempotency_key="idem-stale-01",
            doc_kind="vendor_bill",
            source_channel="api_upload",
            status="PROCESSING",
        )
    )
    job.updated_at = 0.0  # gia lap job ket rat lau (> 300s mac dinh)

    resp = invoke(
        kernel,
        KEY_FINANCE,
        "extract_and_create_draft_vendor_bill",
        {
            "idempotency_key": "idem-stale-01",
            "file_base64": bill_b64,
            "filename": "bill.json",
            "source_channel": "api_upload",
        },
    )
    assert resp["ok"] is True, resp
    creates = [m for m, _ in odoo_transport.created if m == "account.move"]
    assert len(creates) == 1


def test_fresh_processing_job_not_stolen(monkeypatch, kernel, job_store, odoo_transport, bill_b64) -> None:
    """Job PROCESSING CON MOI (request khac dang chay) -> request trung key
    chi duoc cho, KHONG duoc gianh; qua han cho -> loi ro rang."""
    import odoo_governed.server.handlers as handlers_mod
    from odoo_governed.server.jobs import IngestionJob, new_job_id

    monkeypatch.setattr(handlers_mod, "_IDEM_WAIT_S", 0.5)
    job_store.insert(
        IngestionJob(
            job_id=new_job_id(),
            env="sandbox",
            idempotency_key="idem-fresh-01",
            doc_kind="vendor_bill",
            source_channel="api_upload",
            status="PROCESSING",
        )
    )
    resp = invoke(
        kernel,
        KEY_FINANCE,
        "extract_and_create_draft_vendor_bill",
        {
            "idempotency_key": "idem-fresh-01",
            "file_base64": bill_b64,
            "filename": "bill.json",
            "source_channel": "api_upload",
        },
    )
    assert resp["ok"] is False
    assert resp["error"]["code"] == "VALIDATION_ERROR"
    # Job cu van PROCESSING (khong bi danh chiem), khong co draft nao.
    assert odoo_transport.created == []
