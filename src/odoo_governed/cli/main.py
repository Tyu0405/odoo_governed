"""CLI `odoo-gov`: migrate, serve, keys, killswitch, demo (FR-ENV-03).

demo seed/reset bi khoa cung: chi chay khi APP_ENV=sandbox VA
odoo.governed.env=sandbox VA khong co PROD_LOCK (TC-ENV-02).
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from odoo_governed.adapters.odoo.client import FakeOdooTransport, OdooAdapter
from odoo_governed.config import Settings, get_settings
from odoo_governed.errors import EnvMismatchFatal, GovernedError


def demo_reset_allowed(app_env: str, odoo_env: str | None, prod_lock: bool) -> tuple[bool, str]:
    """Kiem tra 3 dieu kien khoa demo (FR-ENV-03). Ham thuan tuy cho test."""
    if app_env != "sandbox":
        return False, f"APP_ENV={app_env} - demo chi duoc phep tren sandbox"
    if prod_lock:
        return False, "PROD_LOCK=true - demo bi khoa cung"
    if odoo_env != "sandbox":
        return False, f"odoo.governed.env={odoo_env!r} - khong phai sandbox"
    return True, ""


def _adapter_from(settings: Settings) -> OdooAdapter:
    from odoo_governed.server.bootstrap import build_odoo_transport

    return OdooAdapter(build_odoo_transport(settings))


def cmd_migrate(_args: argparse.Namespace) -> int:
    from odoo_governed.db.migrate import apply_migrations

    settings = get_settings()
    if not settings.database_url:
        print("DATABASE_URL chua cau hinh", file=sys.stderr)
        return 2
    applied = apply_migrations(settings.database_url)
    for v in applied:
        print(f"applied {v}")
    if not applied:
        print("da moi nhat")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from odoo_governed.adapters.odoo.env_guard import verify_environment
    from odoo_governed.server.app import serve
    from odoo_governed.server.bootstrap import build_runtime

    settings = get_settings()
    if args.transport:
        settings = settings.model_copy(update={"mcp_transport": args.transport})

    problems = settings.validate_startup()
    if problems:
        for p in problems:
            print(f"CONFIG_ERROR: {p}", file=sys.stderr)
        return 2

    adapter = _adapter_from(settings)
    try:
        verify_environment(
            app_env=settings.app_env,
            expected_odoo_db=settings.expected_odoo_db,
            adapter=adapter,
        )
    except EnvMismatchFatal as exc:
        print(f"ENV_MISMATCH_FATAL: {exc.message}", file=sys.stderr)
        return 2

    serve(settings, build_runtime(settings, adapter=adapter))
    return 0


def cmd_keys(args: argparse.Namespace) -> int:
    from odoo_governed.auth.keys import generate_api_key, hash_api_key
    from odoo_governed.store.pg import PostgresKeyStore

    settings = get_settings()
    if not settings.database_url:
        print("DATABASE_URL chua cau hinh", file=sys.stderr)
        return 2
    PostgresKeyStore(settings.database_url)

    if args.keys_cmd == "create":
        key = generate_api_key()
        import psycopg

        with psycopg.connect(settings.database_url) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO api_keys (key_id, env, key_sha256, caller_id, caller_role) "
                "VALUES (gen_random_uuid(), %s, %s, %s, %s) RETURNING key_id",
                (settings.app_env, hash_api_key(key), args.caller_id, args.role),
            )
            row = cur.fetchone()
            key_id = row[0] if row else "?"
        print(f"key_id={key_id}")
        print(f"api_key={key}  # chi hien 1 lan, he thong chi luu SHA-256")
        return 0
    if args.keys_cmd == "revoke":
        import psycopg

        with psycopg.connect(settings.database_url) as conn, conn.cursor() as cur:
            cur.execute("UPDATE api_keys SET is_active = FALSE WHERE key_id = %s", (args.key_id,))
            n = cur.rowcount
        print("da revoke" if n else "khong tim thay key_id")
        return 0 if n else 1
    return 2


def cmd_killswitch(args: argparse.Namespace) -> int:
    from odoo_governed.store.pg import PostgresFlagStore

    settings = get_settings()
    if not settings.database_url:
        print("DATABASE_URL chua cau hinh", file=sys.stderr)
        return 2
    store = PostgresFlagStore(settings.database_url)
    enabled = args.ks_cmd == "set"
    store.set_flag(
        args.flag,
        settings.app_env,
        enabled,
        reason=args.reason or ("set via odoo-gov" if enabled else "cleared via odoo-gov"),
        actor="odoo-gov-cli",
    )
    print(f"{args.flag}: {'ON' if enabled else 'OFF'} (env={settings.app_env})")
    return 0


def _rag_deps(settings: Settings) -> tuple:
    """PostgresRagStore + EgressFilter + embedder theo cau hinh hien tai."""
    from odoo_governed.egress.filter import EgressFilter
    from odoo_governed.rag.embeddings import build_embedding_provider
    from odoo_governed.store.pg import PostgresRagStore

    if not settings.database_url:
        raise GovernedError("VALIDATION_ERROR", "DATABASE_URL chua cau hinh")
    egress = EgressFilter(settings.data_egress_policy)
    embedder = build_embedding_provider(
        settings.embedding_model,
        dim=settings.embedding_dim,
        egress=egress,
        cache_dir=settings.embedding_cache_dir,
    )
    from odoo_governed.store.pg import check_embedding_dim

    check_embedding_dim(embedder.dim)  # fail fast truoc khi cham DB
    return PostgresRagStore(settings.database_url), embedder


def cmd_rag(args: argparse.Namespace) -> int:
    from odoo_governed.extract.injection import InjectionScanner
    from odoo_governed.rag.ingest import IngestDefaults, ingest_directory, reindex_documents

    settings = get_settings()
    env = args.env or settings.app_env
    store, embedder = _rag_deps(settings)

    if args.rag_cmd == "stats":
        docs = store.list_documents(env)
        print(f"env={env}: {len(docs)} documents, {store.count_chunks(env)} chunks")
        for d in docs:
            print(
                f"  - {d.meta.title} [{d.meta.doc_type}/{d.meta.visibility}"
                f"{':' + ','.join(d.meta.allowed_roles) if d.meta.allowed_roles else ''}]"
                f" model={d.embedding_model}({d.embedding_dim}d) active={d.is_active}"
            )
        return 0

    print(f"embedding: {embedder.model_name} ({embedder.dim}d)", file=sys.stderr)
    if args.rag_cmd == "ingest":
        defaults = IngestDefaults(
            doc_type=args.doc_type,
            visibility=args.visibility,
            allowed_roles=tuple(r.strip() for r in args.roles.split(",")) if args.roles else None,
            version=args.version,
        )
        rep = ingest_directory(
            store,
            embedder,
            Path(args.path),
            env=env,
            defaults=defaults,
            scanner=InjectionScanner(),
        )
        print(
            f"env={env}: scanned={rep.scanned_files} inserted={rep.inserted} "
            f"updated={rep.updated} skipped={rep.skipped} chunks={rep.chunks_written}"
        )
        for w in rep.warnings:
            print(f"warning: {w}", file=sys.stderr)
        return 0

    if args.rag_cmd == "reindex":
        reindex_rep = reindex_documents(store, embedder, env)
        print(
            f"env={env}: reindexed {reindex_rep['docs_reindexed']} docs / "
            f"{reindex_rep['chunks_reindexed']} chunks -> "
            f"{reindex_rep['embedding_model']}({reindex_rep['embedding_dim']}d)"
        )
        return 0
    return 2


def _detect_doc_kind(file_bytes: bytes) -> str:
    """Doan loai chung tu tu payload: JSON co invoice_ref -> vendor_bill; con lai -> crm_rfq."""
    try:
        obj = json.loads(file_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return "crm_rfq"
    if isinstance(obj, dict) and "invoice_ref" in obj:
        return "vendor_bill"
    return "crm_rfq"


def cmd_ingest(args: argparse.Namespace) -> int:
    """Nap 1 chung tu -> extract_and_create_draft_* qua GovernedKernel day du."""
    from odoo_governed.extract.extractor import compute_idempotency_key
    from odoo_governed.server.bootstrap import build_kernel

    settings = get_settings()
    file_bytes = Path(args.file).read_bytes()
    if len(file_bytes) > settings.max_document_bytes:
        print("File vuot 15MB gioi han", file=sys.stderr)
        return 2
    kind = args.kind if args.kind != "auto" else _detect_doc_kind(file_bytes)

    if settings.odoo_base_url:
        adapter = _adapter_from(settings)
    else:
        fixtures = (
            json.loads(Path(args.fake_fixtures).read_text(encoding="utf-8")) if args.fake_fixtures else None
        )
        adapter = OdooAdapter(
            FakeOdooTransport(fixtures or {}, db=settings.expected_odoo_db or "odoo_sandbox")
        )

    api_key = settings.admin_api_key.get_secret_value() or settings.mcp_stdio_api_key
    if not api_key:
        print("Can ADMIN_API_KEY hoac MCP_STDIO_API_KEY de goi kernel", file=sys.stderr)
        return 2

    kernel = build_kernel(settings, adapter=adapter)
    doc_type = "vendor_bill" if kind == "vendor_bill" else "crm_rfq"
    key = compute_idempotency_key(settings.app_env, doc_type, file_bytes)
    if kind == "vendor_bill":
        resp = kernel.invoke(
            api_key=api_key,
            tool_name="extract_and_create_draft_vendor_bill",
            args={
                "idempotency_key": key,
                "file_base64": base64.b64encode(file_bytes).decode(),
                "filename": Path(args.file).name,
                "source_channel": "cli_ingest",
            },
        )
    else:
        resp = kernel.invoke(
            api_key=api_key,
            tool_name="extract_and_create_draft_rfq",
            args={
                "idempotency_key": key,
                "content_text_or_file": file_bytes.decode("utf-8", errors="replace"),
                "source_channel": "cli_ingest",
            },
        )
    print(json.dumps(resp, ensure_ascii=False, indent=2))
    return 0 if resp.get("ok") else 1


def _record_export_audit(
    settings: Settings, ts_from: str, ts_to: str, result_manifest: dict, latency_ms: int
) -> None:
    """INSERT 1 dong audit_logs ghi nhan viec export (bang append-only)."""
    from odoo_governed.audit.logger import AuditEntry, new_trace_id
    from odoo_governed.store.pg import PostgresAuditStore

    if not settings.database_url:
        raise GovernedError("VALIDATION_ERROR", "DATABASE_URL chua cau hinh (can de ghi audit row)")
    args_summary = {"env": settings.app_env, "from": ts_from, "to": ts_to}
    entry = AuditEntry(
        trace_id=new_trace_id(),
        timestamp_utc=datetime.now(UTC),
        env=settings.app_env,
        caller_id="odoo-gov-cli",
        caller_role="admin",
        tool_name="audit_export",
        tool_tier="admin_control",
        input_sha256=hashlib.sha256(json.dumps(args_summary, sort_keys=True).encode("utf-8")).hexdigest(),
        sanitized_args={
            "from": result_manifest["from"],
            "to": result_manifest["to"],
            "row_count": result_manifest["row_count"],
            "files": {f["path"]: f["sha256"] for f in result_manifest["files"]},
        },
        policy_decision="ALLOW",
        latency_ms=latency_ms,
        status="SUCCESS",
    )
    PostgresAuditStore(settings.database_url).append(entry)


def cmd_audit(args: argparse.Namespace) -> int:
    from odoo_governed.audit.export import (
        export_rows,
        iter_audit_rows,
        parse_iso_utc,
        verify_manifest,
    )

    if args.audit_cmd == "verify":
        problems = verify_manifest(Path(args.manifest))
        if problems:
            for p in problems:
                print(f"VERIFY_FAIL: {p}", file=sys.stderr)
            return 1
        print(f"OK: {args.manifest}")
        return 0

    settings = get_settings()
    if args.env != settings.app_env:
        print(
            f"ENV_MISMATCH: --env={args.env} khong khop APP_ENV={settings.app_env}",
            file=sys.stderr,
        )
        return 2
    ts_from = parse_iso_utc(args.ts_from)
    ts_to = parse_iso_utc(args.ts_to)
    if ts_from >= ts_to:
        print("VALIDATION_ERROR: --from phai truoc --to", file=sys.stderr)
        return 2
    # Doc bang tai khoan chi-SELECT (AUDIT_EXPORT_DATABASE_URL), fallback DATABASE_URL.
    read_url = settings.audit_export_database_url or settings.database_url
    if not read_url:
        print("DATABASE_URL chua cau hinh", file=sys.stderr)
        return 2
    t0 = time.monotonic()
    result = export_rows(
        iter_audit_rows(read_url, settings.app_env, ts_from, ts_to),
        Path(args.out),
        env=settings.app_env,
        ts_from=ts_from,
        ts_to=ts_to,
        fmt=args.format,
    )
    latency_ms = int((time.monotonic() - t0) * 1000)
    try:
        _record_export_audit(settings, args.ts_from, args.ts_to, result.manifest, latency_ms)
    except Exception as exc:
        print(f"AUDIT_LOG_ERROR: khong ghi duoc audit row: {exc}", file=sys.stderr)
        return 1
    print(
        f"export {result.manifest['row_count']} rows -> {result.data_path}\nmanifest: {result.manifest_path}"
    )
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    from odoo_governed.cli.demo import (
        _check_local_url,
        _local_odoo_url,
        demo_rehearse,
        demo_reset,
        demo_seed,
        demo_seed_pf,
    )

    settings = get_settings()
    # Chan URL khong local TRUOC khi tao transport/nao mang toi Odoo.
    if bad := _check_local_url(_local_odoo_url(settings)):
        print(f"DEMO_ERROR: {bad}", file=sys.stderr)
        return 2
    odoo_env = None
    if settings.odoo_service_api_key and not settings.odoo_service_api_key.startswith("CHANGE_ME"):
        try:
            odoo_env = _adapter_from(settings).get_governed_env()
        except Exception:
            odoo_env = None
    if args.demo_cmd == "seed":
        return demo_seed(settings)
    if args.demo_cmd == "seed-pf":
        return demo_seed_pf(settings)
    if args.demo_cmd == "reset":
        return demo_reset(settings, odoo_env=odoo_env)
    if args.demo_cmd == "rehearse":
        return demo_rehearse(settings)
    return 2


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="odoo-gov", description="Governed Odoo MCP admin CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("migrate", help="chay SQL migrations").set_defaults(func=cmd_migrate)

    sp = sub.add_parser("serve", help="chay MCP server")
    sp.add_argument("--transport", choices=["stdio", "streamable-http"], default=None)
    sp.set_defaults(func=cmd_serve)

    kp = sub.add_parser("keys", help="quan ly Scoped API Key")
    ksub = kp.add_subparsers(dest="keys_cmd", required=True)
    kc = ksub.add_parser("create")
    kc.add_argument("--caller-id", required=True)
    kc.add_argument("--role", required=True, choices=["admin", "finance", "sales", "auditor"])
    kr = ksub.add_parser("revoke")
    kr.add_argument("--key-id", required=True)
    kp.set_defaults(func=cmd_keys)

    ksp = sub.add_parser("killswitch", help="bat/tat kill switch")
    kssub = ksp.add_subparsers(dest="ks_cmd", required=True)
    ks = kssub.add_parser("set")
    ks.add_argument("--flag", required=True, help="GLOBAL_READ_ONLY | FULL_SHUTDOWN | TOOL_DISABLE:<tool>")
    ks.add_argument("--reason", default="")
    kcl = kssub.add_parser("clear")
    kcl.add_argument("--flag", required=True)
    ksp.set_defaults(func=cmd_killswitch)

    ap = sub.add_parser("audit", help="export/verify audit_logs (cold storage)")
    asub = ap.add_subparsers(dest="audit_cmd", required=True)
    ae = asub.add_parser("export", help="xuat audit_logs theo khoang nua mo [from, to) UTC")
    ae.add_argument("--from", dest="ts_from", required=True, help="ISO 8601 UTC")
    ae.add_argument("--to", dest="ts_to", required=True, help="ISO 8601 UTC, khong gom bien")
    ae.add_argument("--out", required=True, help="thu muc output (khong ghi de file cu)")
    ae.add_argument("--format", choices=["jsonl", "jsonl.gz"], default="jsonl.gz")
    ae.add_argument("--env", required=True, help="phai khop APP_ENV")
    av = asub.add_parser("verify", help="tinh lai sha256 + so dong theo manifest")
    av.add_argument("manifest", help="duong dan manifest.json")
    ap.set_defaults(func=cmd_audit)

    dp = sub.add_parser("demo", help="seed/reset sandbox (khoa tren prod)")
    dsub = dp.add_subparsers(dest="demo_cmd", required=True)
    dsub.add_parser("seed")
    dsub.add_parser(
        "seed-pf",
        help="cai hsoft_personal_finance + seed user A/B (can ODOO_EXTRA_ADDONS_PATH)",
    )
    dsub.add_parser("reset")
    dsub.add_parser("rehearse", help="dien tap 5 phan doan demo tren MCP sandbox dang chay")
    dp.set_defaults(func=cmd_demo)

    rp = sub.add_parser("rag", help="nap tai lieu RAG / reindex / stats (can DATABASE_URL)")
    rsub = rp.add_subparsers(dest="rag_cmd", required=True)
    ri = rsub.add_parser("ingest", help="nap de quy file .md/.txt/.json vao rag_documents+rag_chunks")
    ri.add_argument("path", help="file hoac thu muc (vd sandbox/seed_data/sop_docs)")
    ri.add_argument("--env", default=None, help="mac dinh = APP_ENV")
    ri.add_argument(
        "--doc-type",
        default=None,
        choices=["sop", "policy", "contract", "catalog", "invoice_archive"],
    )
    ri.add_argument("--visibility", default=None, choices=["public", "restricted"])
    ri.add_argument("--roles", default=None, help="allowed_roles mac dinh, vd 'finance,admin'")
    ri.add_argument("--version", default="1.0")
    rr = rsub.add_parser("reindex", help="re-embed docs co embedding_model/dim khac provider hien tai")
    rr.add_argument("--env", default=None)
    rs = rsub.add_parser("stats", help="dem documents/chunks theo env")
    rs.add_argument("--env", default=None)
    rp.set_defaults(func=cmd_rag)

    ip = sub.add_parser("ingest", help="nap 1 chung tu -> boc tach -> draft qua kernel")
    ip.add_argument("file", help="duong dan file chung tu (JSON fixture / text)")
    ip.add_argument("--kind", choices=["auto", "vendor_bill", "crm_rfq"], default="auto")
    ip.add_argument(
        "--fake-fixtures",
        default=None,
        help="JSON {model: [rows]} nap vao FakeOdooTransport (khi khong co ODOO_BASE_URL)",
    )
    ip.set_defaults(func=cmd_ingest)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except GovernedError as exc:
        print(f"{exc.code}: {exc.message}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
