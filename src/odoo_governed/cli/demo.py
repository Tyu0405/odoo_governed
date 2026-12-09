"""odoo-gov demo seed / demo reset - ghi seed_data len Odoo 19 sandbox that.

Luong (chi chay khi khoa demo mo - FR-ENV-03):
1. `docker compose -f deploy/compose.sandbox.yml up -d odoo-db odoo`
2. Tao DB + cai module + addon: `odoo -d <db> -i governed_service`.
3. `odoo shell` chay sandbox/scripts/odoo_seed.py (superuser): marker env,
   svc user + API key, upsert partners/products/stock.
4. Ghi ODOO_SERVICE_API_KEY vao deploy/.env.sandbox + verify JSON-2.

demo reset: xoa ban ghi AI draft (create_uid=svc) roi upsert lai seed data.
Toan bo thao tac Odoo di qua service `odoo` cua compose sandbox - khong the
cham vao Odoo remote/prod.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx

from odoo_governed.adapters.odoo.client import OdooAdapter
from odoo_governed.adapters.odoo.transport import Json2Transport
from odoo_governed.config import Settings
from odoo_governed.errors import GovernedError

REPO_ROOT = Path(__file__).resolve().parents[3]
COMPOSE_FILE = REPO_ROOT / "deploy" / "compose.sandbox.yml"
ENV_FILE = REPO_ROOT / "deploy" / ".env.sandbox"
ENV_EXAMPLE = REPO_ROOT / "deploy" / ".env.sandbox.example"
ODOO_SERVICE = "odoo"
INSTALL_TIMEOUT_S = 900
SHELL_TIMEOUT_S = 300
HEALTH_TIMEOUT_S = 180

PF_MODULE = "hsoft_personal_finance"
# Thu muc addon ngoai (ODOO_EXTRA_ADDONS_PATH tren host) duoc mount ro vao
# /mnt/extra-addons-ext - phai khai bao trong --addons-path khi cai module
# hay chay `odoo shell` (exec khong ke thua `command:` cua service).
PF_ADDONS_PATH_ARG = "--addons-path=/mnt/extra-addons,/mnt/extra-addons-ext"

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "odoo"}


def demo_seed_allowed(app_env: str, odoo_env: str | None, prod_lock: bool) -> tuple[bool, str]:
    """Khoa demo seed: chat hon reset o cho cho phep odoo_env=None
    (DB chua provision - marker se duoc tao va kiem chung lai trong shell)."""
    if app_env != "sandbox":
        return False, f"APP_ENV={app_env} - demo chi duoc phep tren sandbox"
    if prod_lock:
        return False, "PROD_LOCK=true - demo bi khoa cung"
    if odoo_env not in (None, "sandbox"):
        return False, f"odoo.governed.env={odoo_env!r} - khong phai sandbox"
    return True, ""


def _err(msg: str) -> int:
    print(f"DEMO_ERROR: {msg}", file=sys.stderr)
    return 2


def _locked(msg: str) -> int:
    print(f"DEMO_LOCKED: {msg}", file=sys.stderr)
    return 3


def _compose_base() -> list[str] | None:
    if not shutil.which("docker"):
        return None
    return ["docker", "compose", "-f", str(COMPOSE_FILE)]


def _run(cmd: list[str], *, timeout: int, input_text: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        input=input_text,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _local_odoo_url(settings: Settings) -> str:
    """URL HTTP toi Odoo sandbox tren host (cho health check + verify)."""
    if settings.odoo_base_url:
        return settings.odoo_base_url
    port = os.environ.get("SANDBOX_ODOO_PORT", "18069")
    return f"http://127.0.0.1:{port}"


def _check_local_url(url: str) -> str | None:
    """Demo chi duoc noi chuyen voi Odoo local/compose - chan tro nham prod."""
    host = urlparse(url).hostname or ""
    if host not in _LOCAL_HOSTS and not host.endswith(".localhost"):
        return f"ODOO_BASE_URL host '{host}' khong phai local - demo chi chay tren sandbox local"
    return None


def _wait_health(base_url: str) -> bool:
    deadline = time.monotonic() + HEALTH_TIMEOUT_S
    with httpx.Client(timeout=5.0) as client:
        while time.monotonic() < deadline:
            try:
                if '"pass"' in client.get(f"{base_url}/web/health").text:
                    return True
            except httpx.HTTPError:
                time.sleep(3)
    return False


def _compose_exec(
    compose: list[str], odoo_args: list[str], *, timeout: int, stdin: str = ""
) -> tuple[int, str]:
    proc = _run(
        [*compose, "exec", "-T", ODOO_SERVICE, *odoo_args],
        timeout=timeout,
        input_text=stdin,
    )
    return proc.returncode, proc.stdout + proc.stderr


def _missing_sandbox_db_password() -> str | None:
    """Fail-closed: khong co password postgres mac dinh trong source.

    `demo seed/seed-pf/reset` truyen --db_password vao `odoo` qua exec -
    bat buoc SANDBOX_ODOO_DB_PASSWORD tren env va phai trung password
    postgres odoo-db da nhan luc `docker compose up` (init volume).
    """
    pw = os.environ.get("SANDBOX_ODOO_DB_PASSWORD", "").strip()
    if not pw or pw.startswith("CHANGE_ME"):
        return (
            "SANDBOX_ODOO_DB_PASSWORD chua dat (hoac con CHANGE_ME) - bat buoc "
            "cho `demo seed/seed-pf/reset`, khong co password mac dinh. Export "
            "cung gia tri da dung luc `docker compose up` (postgres chi nhan "
            "password khi init volume; doi thi phai xoa odoo-db-data va up lai)."
        )
    return None


def _odoo_db_args() -> list[str]:
    """`docker compose exec` di thang vao `odoo`, khong qua entrypoint nen
    phai truyen --db_* tuong minh (entrypoint tu gan luc server start)."""
    if bad := _missing_sandbox_db_password():
        raise RuntimeError(bad)
    pw = os.environ["SANDBOX_ODOO_DB_PASSWORD"].strip()
    return [
        "--db_host",
        "odoo-db",
        "--db_port",
        "5432",
        "--db_user",
        "odoo",
        "--db_password",
        pw,
    ]


def _install_addon(compose: list[str], db: str) -> tuple[bool, str]:
    """`odoo -d <db> -i governed_service` - tu tao DB + cai deps + addon."""
    code, out = _compose_exec(
        compose,
        [
            "odoo",
            "-d",
            db,
            "-i",
            "governed_service",
            "--stop-after-init",
            "--no-http",
            *_odoo_db_args(),
        ],
        timeout=INSTALL_TIMEOUT_S,
    )
    ok = code == 0 and "CRITICAL" not in out and "Failed to load server-wide" not in out
    return ok, out


def _odoo_shell(
    compose: list[str],
    db: str,
    script_name: str,
    envvars: dict[str, str],
    extra_args: list[str] | None = None,
) -> tuple[int, str]:
    """Chay 1 script trong `odoo shell` qua stdin exec(...)."""
    cmd = [*compose, "exec", "-T"]
    for k, v in envvars.items():
        cmd += ["-e", f"{k}={v}"]
    cmd += [
        ODOO_SERVICE,
        "odoo",
        "shell",
        "-d",
        db,
        "--no-http",
        *(extra_args or []),
        *_odoo_db_args(),
    ]
    proc = _run(
        cmd,
        timeout=SHELL_TIMEOUT_S,
        input_text=f'exec(open("{script_name}", encoding="utf-8").read())\n',
    )
    return proc.returncode, proc.stdout + proc.stderr


def _parse_gov_lines(output: str) -> dict:
    found: dict = {}
    for line in output.splitlines():
        line = line.strip()
        if line.startswith("GOV_SVC_APIKEY="):
            found["apikey"] = line.split("=", 1)[1].strip()
        elif line.startswith("GOV_PF_KEY_") and "=" in line:
            k, v = line.split("=", 1)
            found.setdefault("pf_keys", {})[k[len("GOV_PF_KEY_") :]] = v.strip()
        elif line.startswith("GOV_ABORT="):
            found["abort"] = line.split("=", 1)[1].strip()
        elif line.startswith("GOV_RESULT "):
            found["result"] = line[len("GOV_RESULT ") :].strip()
    return found


def _write_env_file(updates: dict[str, str]) -> None:
    """Ghi/cap nhat key vao deploy/.env.sandbox (gitignored)."""
    if not ENV_FILE.exists():
        ENV_FILE.write_text(ENV_EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines()
    seen = set()
    out = []
    for line in lines:
        m = re.match(r"^([A-Z0-9_]+)=", line)
        if m and m.group(1) in updates:
            out.append(f"{m.group(1)}={updates[m.group(1)]}")
            seen.add(m.group(1))
        else:
            out.append(line)
    for k, v in updates.items():
        if k not in seen:
            out.append(f"{k}={v}")
    ENV_FILE.write_text("\n".join(out) + "\n", encoding="utf-8")


def _existing_key_works(base_url: str, db: str, key: str) -> bool:
    """Kiem tra key cu trong .env.sandbox con hieu luc khong (idempotent seed)."""
    if not key or key.startswith("CHANGE_ME"):
        return False
    try:
        t = Json2Transport(base_url, db, key, timeout=10.0)
        t.call("res.users", "context_get", kwargs={})
        return True
    except GovernedError as exc:
        return exc.code not in ("AUTH_DENIED",)


def _compose_up(compose: list[str]) -> tuple[bool, str]:
    proc = _run([*compose, "up", "-d", "odoo-db", "odoo"], timeout=300)
    return proc.returncode == 0, proc.stdout + proc.stderr


def demo_seed(settings: Settings) -> int:
    """`odoo-gov demo seed`: provision Odoo sandbox + ghi seed_data."""
    base_url = _local_odoo_url(settings)
    db = settings.expected_odoo_db or "odoo_sandbox"

    # Chan URL khong local TRUOC khi tao transport/nao mang toi Odoo.
    if bad := _check_local_url(base_url):
        return _err(bad)

    # odoo_env via svc key (neu co) - None khi chua provision (seed dau tien).
    odoo_env = None
    if settings.odoo_service_api_key and not settings.odoo_service_api_key.startswith("CHANGE_ME"):
        try:
            odoo_env = OdooAdapter(
                Json2Transport(base_url, db, settings.odoo_service_api_key)
            ).get_governed_env()
        except GovernedError:
            odoo_env = None
    ok, reason = demo_seed_allowed(settings.app_env, odoo_env, settings.prod_lock)
    if not ok:
        return _locked(reason)

    if bad := _missing_sandbox_db_password():
        return _err(bad)

    compose = _compose_base()
    if compose is None:
        return _err("khong tim thay `docker` tren PATH")
    print("[1/5] docker compose up odoo-db + odoo ...")
    up_ok, out = _compose_up(compose)
    if not up_ok:
        return _err(f"docker compose up that bai:\n{out[-2000:]}")
    if not _wait_health(base_url):
        return _err(f"Odoo chua healthy tai {base_url} sau {HEALTH_TIMEOUT_S}s")

    print(f"[2/5] tao DB '{db}' + cai module + addon governed_service ...")
    ok, out = _install_addon(compose, db)
    if not ok:
        return _err(f"cai addon that bai:\n{out[-4000:]}")
    # restart de http worker nap registry moi
    _run([*compose, "restart", ODOO_SERVICE], timeout=60)
    _wait_health(base_url)

    print("[3/5] seed: svc user + API key + partners/products/stock ...")
    code, out = _odoo_shell(
        compose,
        db,
        "/mnt/sandbox/scripts/odoo_seed.py",
        {"GOV_DATA_DIR": "/mnt/sandbox/seed_data", "GOV_SET_MARKER": "1"},
    )
    gov = _parse_gov_lines(out)
    if "abort" in gov:
        return _err(f"seed bi tu choi trong Odoo: {gov['abort']}")
    if code != 0 or "apikey" not in gov:
        return _err(f"seed script loi:\n{out[-4000:]}")
    svc_key = gov["apikey"]
    print(f"      {gov.get('result', '')}")

    print("[4/5] ghi deploy/.env.sandbox ...")
    _write_env_file(
        {
            "ODOO_SERVICE_API_KEY": svc_key,
            "ODOO_BASE_URL": base_url,
            "EXPECTED_ODOO_DB": db,
        }
    )
    print(f"      da ghi ODOO_SERVICE_API_KEY vao {ENV_FILE}")

    print("[5/5] verify JSON-2 + governed.env ...")
    adapter = OdooAdapter(Json2Transport(base_url, db, svc_key))
    try:
        env_val = adapter.get_governed_env()
    except GovernedError as exc:
        return _err(f"verify JSON-2 that bai: {exc.code} {exc.message}")
    if env_val != "sandbox":
        return _err(f"governed.env={env_val!r} sau seed (mong doi 'sandbox')")
    print("      governed.env=sandbox OK")
    return 0


def _install_pf_module(compose: list[str], db: str) -> tuple[bool, str]:
    """`odoo -d <db> -i hsoft_personal_finance` voi addons-path mo rong."""
    code, out = _compose_exec(
        compose,
        [
            "odoo",
            "-d",
            db,
            "-i",
            PF_MODULE,
            "--stop-after-init",
            "--no-http",
            PF_ADDONS_PATH_ARG,
            *_odoo_db_args(),
        ],
        timeout=INSTALL_TIMEOUT_S,
    )
    ok = (
        code == 0
        and "CRITICAL" not in out
        and "Failed to load server-wide" not in out
        and "No module found" not in out
    )
    return ok, out


def demo_seed_pf(settings: Settings) -> int:
    """`odoo-gov demo seed-pf`: cai hsoft_personal_finance + seed user A/B.

    Yeu cau ODOO_EXTRA_ADDONS_PATH tro toi thu muc addon NGOAI repo tren
    host (compose mount ro vao /mnt/extra-addons-ext). Khoa y het demo
    seed: chi chay khi APP_ENV=sandbox, khong PROD_LOCK, URL local va
    governed.env != 'prod' - trong shell con kiem lai marker.
    """
    base_url = _local_odoo_url(settings)
    db = settings.expected_odoo_db or "odoo_sandbox"

    if bad := _check_local_url(base_url):
        return _err(bad)

    odoo_env = None
    if settings.odoo_service_api_key and not settings.odoo_service_api_key.startswith("CHANGE_ME"):
        try:
            odoo_env = OdooAdapter(
                Json2Transport(base_url, db, settings.odoo_service_api_key)
            ).get_governed_env()
        except GovernedError:
            odoo_env = None
    ok, reason = demo_seed_allowed(settings.app_env, odoo_env, settings.prod_lock)
    if not ok:
        return _locked(reason)

    addons_dir = os.environ.get("ODOO_EXTRA_ADDONS_PATH", "").strip()
    if not addons_dir:
        return _err(
            "ODOO_EXTRA_ADDONS_PATH chua dat - tro toi thu muc addon ngoai "
            f"chua '{PF_MODULE}/__manifest__.py' (compose mount vao /mnt/extra-addons-ext)"
        )
    if not (Path(addons_dir) / PF_MODULE / "__manifest__.py").is_file():
        return _err(f"khong thay {PF_MODULE}/__manifest__.py trong {addons_dir}")

    if bad := _missing_sandbox_db_password():
        return _err(bad)

    compose = _compose_base()
    if compose is None:
        return _err("khong tim thay `docker` tren PATH")

    print("[1/4] docker compose up odoo-db + odoo ...")
    up_ok, out = _compose_up(compose)
    if not up_ok:
        return _err(f"docker compose up that bai:\n{out[-2000:]}")
    if not _wait_health(base_url):
        return _err(f"Odoo chua healthy tai {base_url} sau {HEALTH_TIMEOUT_S}s")

    print(f"[2/4] cai module {PF_MODULE} ...")
    ok, out = _install_pf_module(compose, db)
    if not ok:
        return _err(f"cai {PF_MODULE} that bai:\n{out[-4000:]}")
    # restart de http worker nap registry moi (module moi cai)
    _run([*compose, "restart", ODOO_SERVICE], timeout=60)
    _wait_health(base_url)

    print("[3/4] seed: user A/B + API key + vi/danh muc/giao dich ...")
    code, out = _odoo_shell(
        compose,
        db,
        "/mnt/sandbox/scripts/odoo_seed_pf.py",
        {"GOV_DATA_DIR": "/mnt/sandbox/seed_data", "GOV_SET_MARKER": "1"},
        extra_args=[PF_ADDONS_PATH_ARG],
    )
    gov = _parse_gov_lines(out)
    if "abort" in gov:
        return _err(f"seed bi tu choi trong Odoo: {gov['abort']}")
    keys = gov.get("pf_keys") or {}
    if code != 0 or "A" not in keys or "B" not in keys:
        return _err(f"seed script loi:\n{out[-4000:]}")
    print(f"      {gov.get('result', '')}")

    print("[4/4] ghi deploy/.env.sandbox + verify JSON-2 ...")
    _write_env_file({"PF_USER_A_API_KEY": keys["A"], "PF_USER_B_API_KEY": keys["B"]})
    print(f"      da ghi PF_USER_A/B_API_KEY vao {ENV_FILE}")
    try:
        Json2Transport(base_url, db, keys["A"], timeout=10.0).call("res.users", "context_get", kwargs={})
    except GovernedError as exc:
        return _err(f"verify JSON-2 (user A) that bai: {exc.code} {exc.message}")
    print("      JSON-2 user A OK")
    return 0


def demo_reset(settings: Settings, *, odoo_env: str | None) -> int:
    """`odoo-gov demo reset`: xoa ban ghi AI draft + upsert lai seed data."""
    from odoo_governed.cli.main import demo_reset_allowed as _reset_allowed

    ok, reason = _reset_allowed(settings.app_env, odoo_env, settings.prod_lock)
    if not ok:
        return _locked(reason)

    base_url = _local_odoo_url(settings)
    if bad := _check_local_url(base_url):
        return _err(bad)
    db = settings.expected_odoo_db or "odoo_sandbox"

    if bad := _missing_sandbox_db_password():
        return _err(bad)

    compose = _compose_base()
    if compose is None:
        return _err("khong tim thay `docker` tren PATH")

    print("reset: xoa ban ghi AI draft + upsert lai seed_data ...")
    started = time.monotonic()
    code, out = _odoo_shell(
        compose,
        db,
        "/mnt/sandbox/scripts/odoo_reset.py",
        {"GOV_DATA_DIR": "/mnt/sandbox/seed_data", "GOV_SET_MARKER": "1"},
    )
    gov = _parse_gov_lines(out)
    if "abort" in gov:
        return _err(f"reset bi tu choi trong Odoo: {gov['abort']}")
    if code != 0 or "result" not in gov:
        return _err(f"reset script loi:\n{out[-4000:]}")
    elapsed = time.monotonic() - started
    print(f"      {gov['result']}")
    print(f"done in {elapsed:.1f}s")
    return 0


def demo_rehearse(settings: Settings) -> int:
    """`odoo-gov demo rehearse`: dien tap 6 phan doan demo tren MCP sandbox.

    Goi tool qua streamable-http endpoint that (mcp_probe) + /admin/api/*
    qua AdminClient Bearer (can ADMIN_API_KEY). Can MCP server sandbox dang chay +
    DATABASE_URL (de tao caller key tam + dieu khien kill switch + kiem
    audit). Caller key role finance/sales tao tam trong api_keys
    (caller_id demo-rehearse-*), hoac lay tu env
    DEMO_MCP_FINANCE_KEY / DEMO_MCP_SALES_KEY.
    """
    from odoo_governed.demo.rehearsal import AdminClient, run_rehearsal

    ok, reason = demo_seed_allowed(settings.app_env, "sandbox", settings.prod_lock)
    if not ok:
        return _locked(reason)

    mcp_url = os.environ.get(
        "MCP_BASE_URL",
        f"http://127.0.0.1:{os.environ.get('SANDBOX_MCP_PORT', '8000')}",
    )
    if bad := _check_local_url(mcp_url):
        return _err(bad)

    keys = {
        "finance": _demo_role_key(settings, "finance") or os.environ.get("DEMO_MCP_FINANCE_KEY", ""),
        "sales": _demo_role_key(settings, "sales") or os.environ.get("DEMO_MCP_SALES_KEY", ""),
    }

    def call(role: str, tool: str, args: dict) -> dict:
        key = keys.get(role) or settings.admin_api_key.get_secret_value()
        if not key or key.startswith("CHANGE_ME"):
            return {
                "ok": False,
                "error": {
                    "code": "NO_CALLER_KEY",
                    "message": f"thieu API key role {role} - tao bang `odoo-gov keys create`",
                },
            }
        return _unwrap_tool_result(mcp_probe(mcp_url, key, tool, args))

    set_flag = audit_count = None
    if settings.database_url:
        from odoo_governed.store.pg import PostgresFlagStore

        flag_store = PostgresFlagStore(settings.database_url)
        set_flag = lambda flag, enabled: flag_store.set_flag(  # noqa: E731
            flag, settings.app_env, enabled, reason="demo rehearse", actor="odoo-gov-cli"
        )

        def _audit_count() -> int:
            import psycopg

            with psycopg.connect(settings.database_url) as conn, conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM audit_logs WHERE env = %s", (settings.app_env,))
                row = cur.fetchone()
                return int(row[0]) if row else 0

        audit_count = _audit_count

    # Phan doan Admin Console: cung base URL, Bearer ADMIN_API_KEY +
    # X-Governed-Actor=demo-rehearse. Timeout rong vi sandbox/reset chay
    # dong bo trong request handler.
    admin_http: httpx.Client | None = None
    admin: AdminClient | None = None
    admin_key = settings.admin_api_key.get_secret_value()
    if admin_key and not admin_key.startswith("CHANGE_ME"):
        admin_http = httpx.Client(base_url=mcp_url, timeout=120.0)
        admin = AdminClient(admin_http, admin_key, actor="demo-rehearse")

    try:
        results = run_rehearsal(
            call,
            env=settings.app_env,
            set_flag=set_flag,
            audit_count=audit_count,
            admin=admin,
            flag_settle_s=settings.kill_switch_cache_ttl + 0.5,
        )
    finally:
        if admin_http is not None:
            admin_http.close()
    all_ok = True
    for seg in results:
        mark = "OK " if seg.ok else "FAIL"
        print(f"[{mark}] {seg.name}: {seg.detail}")
        for c in seg.checks:
            print(f"      - {c}")
        all_ok = all_ok and seg.ok
    return 0 if all_ok else 1


def _demo_role_key(settings: Settings, role: str) -> str | None:
    """Tao caller key tam cho role khi co DATABASE_URL (sandbox only)."""
    if not settings.database_url:
        return None
    try:
        import psycopg

        from odoo_governed.auth.keys import generate_api_key, hash_api_key

        key = generate_api_key()
        with psycopg.connect(settings.database_url) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO api_keys (key_id, env, key_sha256, caller_id, caller_role) "
                "VALUES (gen_random_uuid(), %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                (settings.app_env, hash_api_key(key), f"demo-rehearse-{role}", role),
            )
        return key
    except Exception:
        return None


def _unwrap_tool_result(raw: dict) -> dict:
    """Boc JSON-RPC/MCP envelope -> dict ToolResponse cua kernel."""
    res = raw.get("result", raw) if isinstance(raw, dict) else {}
    if isinstance(res, dict):
        sc = res.get("structuredContent")
        if isinstance(sc, dict):
            return sc
        for block in res.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "text":
                try:
                    obj = json.loads(block["text"])
                except (ValueError, KeyError):
                    continue
                if isinstance(obj, dict):
                    return obj
    if isinstance(res, dict):
        return res
    return {"ok": False, "error": {"code": "BAD_RESPONSE", "message": str(raw)[:200]}}


def seed_mcp_caller_key(settings: Settings) -> str | None:
    """Tao 1 MCP caller key role admin cho demo (neu co DATABASE_URL)."""
    if not settings.database_url:
        return None
    try:
        import psycopg

        from odoo_governed.auth.keys import generate_api_key, hash_api_key

        key = generate_api_key()
        with psycopg.connect(settings.database_url) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO api_keys (key_id, env, key_sha256, caller_id, caller_role) "
                "VALUES (gen_random_uuid(), %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                (settings.app_env, hash_api_key(key), "demo-admin", "admin"),
            )
        return key
    except Exception:
        return None


def mcp_probe(base_url: str, api_key: str, tool: str, args: dict) -> dict:
    """Goi 1 tool qua streamable-http MCP endpoint (verify thu cong)."""
    with httpx.Client(base_url=base_url, timeout=30.0) as c:
        # initialize
        r = c.post(
            "/mcp",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Accept": "application/json, text/event-stream",
            },
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "odoo-gov-probe", "version": "0.1"},
                },
            },
        )
        sid = r.headers.get("mcp-session-id")
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        if sid:
            headers["mcp-session-id"] = sid
            c.post(
                "/mcp",
                headers=headers,
                json={"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
            )
        r2 = c.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": tool, "arguments": args},
            },
        )
        body = r2.text
        if "data:" in body:
            body = next(ln[5:] for ln in body.splitlines() if ln.startswith("data:") and "result" in ln)
        return json.loads(body)
