"""CLI `odoo-gov`: migrate, serve, keys, killswitch, demo (FR-ENV-03).

demo seed/reset bi khoa cung: chi chay khi APP_ENV=sandbox VA
odoo.governed.env=sandbox VA khong co PROD_LOCK (TC-ENV-02).
"""

from __future__ import annotations

import argparse
import sys

from odoo_governed.adapters.odoo.client import OdooAdapter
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
    from odoo_governed.server.bootstrap import build_kernel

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

    serve(settings, build_kernel(settings, adapter=adapter))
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


def cmd_demo(args: argparse.Namespace) -> int:
    from odoo_governed.cli.demo import _check_local_url, _local_odoo_url, demo_reset, demo_seed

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
    if args.demo_cmd == "reset":
        return demo_reset(settings, odoo_env=odoo_env)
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

    dp = sub.add_parser("demo", help="seed/reset sandbox (khoa tren prod)")
    dsub = dp.add_subparsers(dest="demo_cmd", required=True)
    dsub.add_parser("seed")
    dsub.add_parser("reset")
    dp.set_defaults(func=cmd_demo)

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
