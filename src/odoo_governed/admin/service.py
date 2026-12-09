"""AdminService: nghiep vu Admin Console + /admin/api/*.

Quy tac:
- Moi thao tac quan tri ghi `audit_logs` voi tool_tier='admin_control',
  caller_id='admin-console', args da qua redactor (khong bao gio plaintext key).
- Extractor doc key da luu: cau hinh trong `admin_egress_config` (key ma hoa
  bang ADMIN_MASTER_KEY) UU TIEN hon bien moi truong OPENROUTER_API_KEY/
  EXTRACTOR_MODEL/DATA_EGRESS_POLICY - env chi la gia tri bootstrap.
- Fail-closed: thieu ADMIN_MASTER_KEY khi can giai ma -> GovernedError.
"""

from __future__ import annotations

import re
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from odoo_governed.admin.crypto import decrypt_secret, encrypt_secret, mask_secret
from odoo_governed.admin.stores import (
    AuditListFilters,
    EgressConfigRecord,
    EgressConfigStore,
    entry_to_dict,
)
from odoo_governed.audit.logger import AuditLogger, new_trace_id
from odoo_governed.auth.context import ROLES
from odoo_governed.auth.keys import ApiKeyRecord, generate_api_key, hash_api_key
from odoo_governed.cli.main import demo_reset_allowed
from odoo_governed.config import Settings
from odoo_governed.egress.filter import EgressFilter
from odoo_governed.errors import ErrorCode, GovernedError
from odoo_governed.policy.killswitch import (
    FULL_SHUTDOWN,
    GLOBAL_READ_ONLY,
    TOOL_DISABLE_PREFIX,
    FlagStore,
    KillSwitch,
)
from odoo_governed.server.contracts import TOOL_CONTRACTS

ADMIN_ACTOR = "admin-console"
_CALLER_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")
_MIN_REASON_LEN = 5
_ZDR_PING_MESSAGE = "zdr-connectivity-check"


def _probe_db(settings: Settings) -> bool:
    """SELECT 1 tren service DB; True khi khong cau hinh DB (in-memory)."""
    if not settings.database_url:
        return True
    try:
        import psycopg

        with psycopg.connect(settings.database_url, connect_timeout=2) as conn:
            conn.execute("SELECT 1")
        return True
    except Exception:
        return False


def _probe_odoo(settings: Settings) -> bool:
    """GET /web/health tren Odoo; True khi chua cau hinh ODOO_BASE_URL."""
    if not settings.odoo_base_url:
        return True
    try:
        r = httpx.get(f"{settings.odoo_base_url}/web/health", timeout=2.0)
        return r.status_code == 200 and '"pass"' in r.text
    except Exception:
        return False


def resolve_egress_config(settings: Settings, config_store: EgressConfigStore) -> EgressConfigRecord:
    """Cau hinh egress hieu luc: stored (Admin Console) > env (bootstrap)."""
    stored = config_store.get(settings.app_env)
    if stored is not None:
        return stored
    return EgressConfigRecord(
        env=settings.app_env,
        data_egress_policy=settings.data_egress_policy,
        extractor_model=settings.extractor_model,
        openrouter_key_masked=(
            mask_secret(settings.openrouter_api_key.get_secret_value())
            if settings.openrouter_api_key.get_secret_value()
            else None
        ),
        updated_by="env",
    )


def resolve_openrouter_key(settings: Settings, config_store: EgressConfigStore) -> str:
    """Key extractor hieu luc: stored (ma hoa, giai bang ADMIN_MASTER_KEY) > env.

    Stored co nhung khong giai ma duoc (thieu/sai master key) -> fail-closed.
    """
    stored = config_store.get(settings.app_env)
    if stored is not None and stored.openrouter_key_enc:
        master = settings.admin_master_key.get_secret_value()
        return decrypt_secret(master, stored.openrouter_key_enc)
    return settings.openrouter_api_key.get_secret_value()


def test_zdr_connection(
    *,
    api_key: str,
    model: str,
    base_url: str,
    egress: EgressFilter,
    transport: httpx.BaseTransport | None = None,
    timeout_s: float = 15.0,
) -> dict[str, Any]:
    """Kiem tra ket noi OpenRouter ZDR. KHONG gui du lieu ERP: payload co
    dinh chi gom 1 message 'ping' + rang buoc zdr/data_collection ep cung."""
    url = f"{base_url.rstrip('/')}/chat/completions"
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": _ZDR_PING_MESSAGE}],
        "provider": {"zdr": True, "data_collection": "deny"},
        "max_tokens": 1,
    }
    egress.assert_allowed(url, provider="openrouter:zdr")
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    started = time.monotonic()
    try:
        with httpx.Client(timeout=timeout_s, transport=transport) as client:
            resp = client.post(url, json=payload, headers=headers)
    except httpx.HTTPError as exc:
        return {
            "ok": False,
            "model": model,
            "provider_zdr": True,
            "data_collection": "deny",
            "error": f"Khong ket noi duoc OpenRouter: {type(exc).__name__}",
        }
    latency_ms = int((time.monotonic() - started) * 1000)
    if resp.status_code != 200:
        return {
            "ok": False,
            "latency_ms": latency_ms,
            "model": model,
            "provider_zdr": True,
            "data_collection": "deny",
            "error": f"OpenRouter HTTP {resp.status_code}: {resp.text[:200]}",
        }
    return {
        "ok": True,
        "latency_ms": latency_ms,
        "model": model,
        "provider_zdr": True,
        "data_collection": "deny",
    }


class AdminService:
    """Facade cho /admin/api/*: kill switch, keys, egress, audit, reset."""

    def __init__(
        self,
        *,
        settings: Settings,
        flag_store: FlagStore,
        audit_logger: AuditLogger,
        audit_reader: Any,
        key_store: Any,
        egress_config_store: EgressConfigStore,
        killswitch: KillSwitch,
        egress: EgressFilter,
        adapter: Any = None,
        policy: Any = None,
        set_extractor: Callable[[Any], None] | None = None,
        reset_fn: Callable[[Settings, str | None], int] | None = None,
        zdr_transport: httpx.BaseTransport | None = None,
        credential_store: Any = None,
        pf_resolver: Any = None,
    ) -> None:
        self._s = settings
        self._flags = flag_store
        self._audit_logger = audit_logger
        self._reader = audit_reader
        self._keys = key_store
        self._cfg_store = egress_config_store
        self._ks = killswitch
        self._egress = egress
        self._adapter = adapter
        self._policy = policy
        self._set_extractor = set_extractor
        self._reset_fn = reset_fn or self._default_reset
        self._zdr_transport = zdr_transport
        self._cred_store = credential_store
        self._pf_resolver = pf_resolver

    # ---------- audit ----------

    def _audit(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        decision: str = "ALLOW",
        status: str = "SUCCESS",
        started: float,
        actor: str = ADMIN_ACTOR,
        deny_reason: str | None = None,
        error_code: str | None = None,
    ) -> None:
        self._audit_logger.record(
            trace_id=new_trace_id(),
            env=self._s.app_env,
            caller_id=actor,
            caller_role="admin",
            tool_name=tool_name,
            tool_tier="admin_control",
            args=args,
            policy_decision=decision,
            status=status,
            started_monotonic=started,
            deny_reason=deny_reason,
            error_code=error_code,
        )

    def record_auth_failure(self, *, actor: str | None = None, detail: str = "") -> None:
        """Ghi 1 lan xac thuc Bearer that bai (truoc khi co actor hop le)."""
        args: dict[str, Any] = {"result": "denied"}
        if actor:
            args["actor"] = actor
        self._audit(
            "admin_auth",
            args,
            decision="DENY",
            status="BLOCKED",
            deny_reason=detail or None,
            started=time.monotonic(),
        )

    # ---------- overview ----------

    def overview(self) -> dict[str, Any]:
        env = self._s.app_env
        since = datetime.now(UTC) - timedelta(hours=24)
        flags = (
            self._flags.list_all(env) if hasattr(self._flags, "list_all") else self._flags.list_enabled(env)
        )
        stats = self._reader.stats_24h(env, since)
        series = self._reader.hourly_series(env, since)
        recent, _ = self._reader.list_entries(
            AuditListFilters(env=env, ts_from=since, ts_to=datetime.now(UTC), limit=50)
        )
        recent_blocked = [r for r in recent if r["policy_decision"] in ("DENY", "KILL_SWITCH_BLOCKED")][:4]

        disabled = {
            f.flag_key[len(TOOL_DISABLE_PREFIX) :]
            for f in flags
            if f.is_enabled and f.flag_key.startswith(TOOL_DISABLE_PREFIX)
        }
        tools = [
            {"name": c.name, "tier": c.tier, "disabled": c.name in disabled} for c in TOOL_CONTRACTS.values()
        ]
        active_levels = [f.flag_key for f in flags if f.is_enabled]

        return {
            "env": env,
            "expected_odoo_db": self._s.expected_odoo_db,
            "prod_lock": self._s.prod_lock,
            "handshake_ok": True,
            "admin_key_fp": self._admin_fp(),
            "checks": {
                "odoo": _probe_odoo(self._s),
                "db": _probe_db(self._s),
                "openrouter": ("blocked(local_only)" if self._egress.policy == "local_only" else "zdr_ready"),
            },
            "kill_switch": {
                "flags": [
                    {
                        "flag_key": f.flag_key,
                        "is_enabled": f.is_enabled,
                        "reason": f.reason,
                        "updated_by": f.updated_by,
                        "updated_at": (
                            f.updated_at.isoformat() if hasattr(f.updated_at, "isoformat") else f.updated_at
                        ),
                    }
                    for f in flags
                ],
                "active": active_levels,
            },
            "tools": tools,
            "stats_24h": {
                "total": sum(stats.values()),
                "allow": stats.get("ALLOW", 0),
                "deny": stats.get("DENY", 0),
                "kill_switch_blocked": stats.get("KILL_SWITCH_BLOCKED", 0),
            },
            "hourly_series": [
                {**b, "hour": b["hour"].isoformat() if hasattr(b["hour"], "isoformat") else b["hour"]}
                for b in series
            ],
            "recent_blocked": recent_blocked,
        }

    def _admin_fp(self) -> str:
        from odoo_governed.admin.auth import admin_key_fingerprint

        return admin_key_fingerprint(self._s.admin_api_key.get_secret_value())

    # ---------- kill switch ----------

    def set_killswitch(
        self, *, flag_key: str, is_enabled: bool, reason: str, actor: str = ADMIN_ACTOR
    ) -> dict[str, Any]:
        started = time.monotonic()
        valid_flags = {GLOBAL_READ_ONLY, FULL_SHUTDOWN}
        if flag_key in valid_flags:
            pass
        elif flag_key.startswith(TOOL_DISABLE_PREFIX):
            tool = flag_key[len(TOOL_DISABLE_PREFIX) :]
            if tool not in TOOL_CONTRACTS:
                raise GovernedError(
                    ErrorCode.VALIDATION_ERROR, f"Tool '{tool}' khong ton tai cho TOOL_DISABLE"
                )
        else:
            raise GovernedError(ErrorCode.VALIDATION_ERROR, f"flag_key khong hop le: {flag_key}")
        if len((reason or "").strip()) < _MIN_REASON_LEN:
            raise GovernedError(ErrorCode.VALIDATION_ERROR, "reason bat buoc (toi thieu 5 ky tu)")
        self._flags.set_flag(
            flag_key,
            self._s.app_env,
            is_enabled,
            reason=reason.strip(),
            actor=actor,
        )
        self._ks.invalidate_cache()
        self._audit(
            "killswitch_update",
            {"flag_key": flag_key, "is_enabled": is_enabled, "reason": reason.strip()},
            started=started,
            actor=actor,
        )
        return {
            "flag_key": flag_key,
            "is_enabled": is_enabled,
            "applied_in_ms": int((time.monotonic() - started) * 1000),
        }

    # ---------- audit viewer + export ----------

    def list_audit(self, filters: AuditListFilters) -> dict[str, Any]:
        rows, total = self._reader.list_entries(filters)
        return {
            "rows": rows,
            "total": total,
            "counts": self._reader.decision_counts(filters),
        }

    def export_audit(
        self, *, ts_from: datetime, ts_to: datetime, fmt: str = "jsonl.gz", actor: str = ADMIN_ACTOR
    ) -> dict[str, Any]:
        """Chay export cold archive bang code export san co."""
        from odoo_governed.audit.export import export_rows, iter_audit_rows

        started = time.monotonic()
        if ts_from >= ts_to:
            raise GovernedError(ErrorCode.VALIDATION_ERROR, "--from phai truoc --to")
        read_url = self._s.audit_export_database_url or self._s.database_url
        if read_url:
            rows_iter: Any = iter_audit_rows(read_url, self._s.app_env, ts_from, ts_to)
        else:
            entries = (
                entry_to_dict(e)
                for e in self._reader_entries()
                if e.env == self._s.app_env and ts_from <= e.timestamp_utc <= ts_to
            )
            rows_iter = entries
        with tempfile.TemporaryDirectory(prefix="ogov_audit_") as tmp:
            result = export_rows(
                rows_iter,
                Path(tmp),
                env=self._s.app_env,
                ts_from=ts_from,
                ts_to=ts_to,
                fmt=fmt,
            )
            data_bytes = result.data_path.read_bytes()
            data_name = result.data_path.name
        self._audit(
            "audit_export",
            {
                "from": ts_from.isoformat(),
                "to": ts_to.isoformat(),
                "row_count": result.manifest["row_count"],
            },
            started=started,
            actor=actor,
        )
        return {
            "manifest": result.manifest,
            "filename": data_name,
            "data": data_bytes,
        }

    def _reader_entries(self) -> list[Any]:
        """Entries in-memory (che do khong DB) cho export."""
        entries = getattr(self._reader, "_store", None)
        return list(getattr(entries, "entries", []))

    # ---------- scoped API keys ----------

    def list_keys(self) -> dict[str, Any]:
        records = self._keys.list_keys(self._s.app_env)
        now = datetime.now(UTC)
        return {
            "keys": [
                {
                    "key_id": r.key_id,
                    "key_sha256_prefix": r.key_sha256[:12],
                    "caller_id": r.caller_id,
                    "caller_role": r.caller_role,
                    "is_active": r.is_active,
                    "is_expired": bool(r.expires_at and r.expires_at <= now),
                    "expires_at": r.expires_at.isoformat() if r.expires_at else None,
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                }
                for r in records
            ]
        }

    def create_key(
        self,
        *,
        caller_id: str,
        caller_role: str,
        expires_at: datetime | None,
        actor: str = ADMIN_ACTOR,
    ) -> dict[str, Any]:
        started = time.monotonic()
        if not _CALLER_SLUG_RE.match(caller_id or ""):
            raise GovernedError(
                ErrorCode.VALIDATION_ERROR,
                "caller_id phai dang slug (vd 'cursor-sales-hn'): [a-z0-9][a-z0-9_-]{1,62}",
            )
        if caller_role not in ROLES:
            raise GovernedError(ErrorCode.VALIDATION_ERROR, f"role khong hop le: {caller_role}")
        if expires_at is not None and expires_at <= datetime.now(UTC):
            raise GovernedError(ErrorCode.VALIDATION_ERROR, "expires_at phai o tuong lai")

        plaintext = generate_api_key()
        record = ApiKeyRecord(
            key_id="",
            env=self._s.app_env,
            key_sha256=hash_api_key(plaintext),
            caller_id=caller_id,
            caller_role=caller_role,
            is_active=True,
            expires_at=expires_at,
            created_at=datetime.now(UTC),
        )
        key_id = self._keys.insert_key(record)
        self._audit(
            "api_key_create",
            {"caller_id": caller_id, "caller_role": caller_role, "expires_at": expires_at},
            started=started,
            actor=actor,
        )
        return {
            "key_id": key_id,
            "caller_id": caller_id,
            "caller_role": caller_role,
            "expires_at": expires_at.isoformat() if expires_at else None,
            "key_sha256": record.key_sha256,
            # Plaintext dung 1 lan trong response - khong bao gio luu/hien lai.
            "plaintext_key": plaintext,
        }

    def revoke_key(self, *, key_id: str, reason: str = "", actor: str = ADMIN_ACTOR) -> dict[str, Any]:
        started = time.monotonic()
        if not self._keys.revoke_key(key_id):
            raise GovernedError(ErrorCode.VALIDATION_ERROR, f"khong tim thay key_id: {key_id}")
        self._audit(
            "api_key_revoke",
            {"key_id": key_id, "reason": reason},
            started=started,
            actor=actor,
        )
        return {"key_id": key_id, "is_active": False}

    # ---------- user Odoo credentials (pf_* per-user) ----------

    def _require_cred_store(self) -> Any:
        if self._cred_store is None:
            raise GovernedError(ErrorCode.VALIDATION_ERROR, "credential store chua cau hinh")
        return self._cred_store

    @staticmethod
    def _cred_public(r: Any) -> dict[str, Any]:
        """GET chi tra masked - KHONG BAO GIO tra api_key_enc hay plaintext."""
        return {
            "scoped_key_id": r.scoped_key_id,
            "odoo_login": r.odoo_login,
            "odoo_uid": r.odoo_uid,
            "api_key_masked": r.api_key_masked,
            "expires_at": r.expires_at.isoformat() if r.expires_at else None,
            "is_expired": r.is_expired(),
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "rotated_at": r.rotated_at.isoformat() if r.rotated_at else None,
        }

    def list_credentials(self) -> dict[str, Any]:
        store = self._require_cred_store()
        return {"credentials": [self._cred_public(r) for r in store.list(self._s.app_env)]}

    def attach_credential(
        self,
        *,
        scoped_key_id: str,
        odoo_login: str,
        odoo_uid: int,
        odoo_api_key: str,
        expires_at: datetime | None,
        actor: str = ADMIN_ACTOR,
    ) -> dict[str, Any]:
        """Gan/xoay API key Odoo cho 1 scoped key. Write-only: plaintext chi
        di qua ma hoa AES-256-GCM; response + audit khong bao gio chua key."""
        from odoo_governed.auth.odoo_credentials import UserOdooCredential

        started = time.monotonic()
        store = self._require_cred_store()
        if not (odoo_login or "").strip():
            raise GovernedError(ErrorCode.VALIDATION_ERROR, "odoo_login bat buoc")
        if not isinstance(odoo_uid, int) or isinstance(odoo_uid, bool) or odoo_uid <= 0:
            raise GovernedError(ErrorCode.VALIDATION_ERROR, "odoo_uid phai la so nguyen > 0")
        if not (odoo_api_key or "").strip():
            raise GovernedError(ErrorCode.VALIDATION_ERROR, "odoo_api_key bat buoc")
        if expires_at is None:
            raise GovernedError(
                ErrorCode.VALIDATION_ERROR,
                "expires_at BAT BUOC - key Odoo khong co han bi tu choi",
            )
        if expires_at <= datetime.now(UTC):
            raise GovernedError(ErrorCode.VALIDATION_ERROR, "expires_at phai o tuong lai")

        # Scoped key phai ton tai + dang active - khong gan credential cho key ao.
        record = None
        for k in self._keys.list_keys(self._s.app_env):
            if k.key_id == scoped_key_id:
                record = k
                break
        if record is None or not record.is_active:
            raise GovernedError(
                ErrorCode.VALIDATION_ERROR,
                f"scoped key {scoped_key_id} khong ton tai hoac da revoke",
            )

        master = self._s.admin_master_key.get_secret_value()
        if not master:
            self._audit(
                "credential_attach",
                {"scoped_key_id": scoped_key_id, "odoo_login": odoo_login},
                decision="DENY",
                status="BLOCKED",
                deny_reason="ADMIN_MASTER_KEY chua cau hinh",
                started=started,
                actor=actor,
            )
            raise GovernedError(
                ErrorCode.VALIDATION_ERROR,
                "ADMIN_MASTER_KEY chua cau hinh - tu choi luu credential (fail-closed)",
            )
        # Verify uid that voi Odoo TRUOC khi luu: api key phai resolve ra dung
        # odoo_uid da khai - sai key/sai uid thi tu choi gan (fail-closed).
        if self._pf_resolver is None:
            self._audit(
                "credential_attach",
                {"scoped_key_id": scoped_key_id, "odoo_login": odoo_login},
                decision="DENY",
                status="BLOCKED",
                deny_reason="profile odoo_nh chua cau hinh - khong verify duoc uid",
                started=started,
                actor=actor,
            )
            raise GovernedError(
                ErrorCode.VALIDATION_ERROR,
                "Profile odoo_nh chua cau hinh - khong verify duoc uid, tu choi gan credential",
            )
        try:
            actual_uid = self._pf_resolver.verify_key_uid(odoo_api_key.strip())
        except GovernedError as exc:
            self._audit(
                "credential_attach",
                {"scoped_key_id": scoped_key_id, "odoo_login": odoo_login},
                decision="DENY",
                status="BLOCKED",
                deny_reason=f"verify uid that bai: {exc.message}",
                error_code=exc.code,
                started=started,
                actor=actor,
            )
            raise GovernedError(
                ErrorCode.VALIDATION_ERROR,
                f"Khong verify duoc uid voi Odoo: {exc.message} - tu choi gan credential",
            ) from exc
        if actual_uid != odoo_uid:
            self._audit(
                "credential_attach",
                {"scoped_key_id": scoped_key_id, "odoo_login": odoo_login},
                decision="DENY",
                status="BLOCKED",
                deny_reason=f"odoo_uid khai {odoo_uid} != uid that {actual_uid}",
                started=started,
                actor=actor,
            )
            raise GovernedError(
                ErrorCode.VALIDATION_ERROR,
                f"odoo_uid khai ({odoo_uid}) khong khop uid that cua key ({actual_uid})"
                " - tu choi gan credential",
            )
        rotating = store.get(scoped_key_id, self._s.app_env) is not None
        cred = UserOdooCredential(
            scoped_key_id=scoped_key_id,
            env=self._s.app_env,
            odoo_login=odoo_login.strip(),
            odoo_uid=odoo_uid,
            api_key_enc=encrypt_secret(master, odoo_api_key.strip()),
            api_key_masked=mask_secret(odoo_api_key.strip()),
            expires_at=expires_at,
        )
        store.put(cred)
        if self._pf_resolver is not None:
            self._pf_resolver.invalidate(scoped_key_id)
        self._audit(
            "credential_rotate" if rotating else "credential_attach",
            {
                "scoped_key_id": scoped_key_id,
                "odoo_login": cred.odoo_login,
                "odoo_uid": cred.odoo_uid,
                "api_key_masked": cred.api_key_masked,
                "expires_at": expires_at.isoformat(),
            },
            started=started,
            actor=actor,
        )
        return self._cred_public(store.get(scoped_key_id, self._s.app_env))

    def revoke_credential(
        self, *, scoped_key_id: str, reason: str = "", actor: str = ADMIN_ACTOR
    ) -> dict[str, Any]:
        """Thu hoi credential: xoa khoi store - pf_* fail-closed ngay sau do."""
        started = time.monotonic()
        store = self._require_cred_store()
        if not store.delete(scoped_key_id, self._s.app_env):
            raise GovernedError(
                ErrorCode.VALIDATION_ERROR,
                f"khong tim thay credential cho scoped key {scoped_key_id}",
            )
        if self._pf_resolver is not None:
            self._pf_resolver.invalidate(scoped_key_id)
        self._audit(
            "credential_revoke",
            {"scoped_key_id": scoped_key_id, "reason": reason},
            started=started,
            actor=actor,
        )
        return {"scoped_key_id": scoped_key_id, "revoked": True}

    # ---------- egress config ----------

    def get_egress_config(self) -> dict[str, Any]:
        cfg = resolve_egress_config(self._s, self._cfg_store)
        return {
            "data_egress_policy": cfg.data_egress_policy,
            "extractor_model": cfg.extractor_model,
            "zdr_enforced": True,
            "data_collection": "deny",
            "openrouter_key_masked": cfg.openrouter_key_masked,
            "openrouter_key_updated_at": (
                cfg.openrouter_key_updated_at.isoformat() if cfg.openrouter_key_updated_at else None
            ),
            "master_key_set": bool(self._s.admin_master_key.get_secret_value()),
            "updated_by": cfg.updated_by,
            "updated_at": cfg.updated_at.isoformat() if cfg.updated_at else None,
        }

    def put_egress_config(
        self,
        *,
        data_egress_policy: str,
        extractor_model: str,
        openrouter_api_key: str | None = None,
        actor: str = ADMIN_ACTOR,
    ) -> dict[str, Any]:
        started = time.monotonic()
        if data_egress_policy not in ("local_only", "cloud_zdr"):
            raise GovernedError(
                ErrorCode.VALIDATION_ERROR,
                f"data_egress_policy khong hop le: {data_egress_policy}",
            )
        if not extractor_model:
            raise GovernedError(ErrorCode.VALIDATION_ERROR, "extractor_model bat buoc")
        if openrouter_api_key is not None and not isinstance(openrouter_api_key, str):
            raise GovernedError(ErrorCode.VALIDATION_ERROR, "openrouter_api_key phai la chuoi")

        prev = resolve_egress_config(self._s, self._cfg_store)
        key_enc = prev.openrouter_key_enc
        key_masked = prev.openrouter_key_masked
        key_updated_at = prev.openrouter_key_updated_at
        if openrouter_api_key:
            master = self._s.admin_master_key.get_secret_value()
            if not master:
                self._audit(
                    "egress_config_update",
                    {"data_egress_policy": data_egress_policy, "openrouter_key": "rejected"},
                    decision="DENY",
                    status="BLOCKED",
                    deny_reason="ADMIN_MASTER_KEY chua cau hinh",
                    started=started,
                    actor=actor,
                )
                raise GovernedError(
                    ErrorCode.VALIDATION_ERROR,
                    "ADMIN_MASTER_KEY chua cau hinh - tu choi luu key (fail-closed)",
                )
            key_enc = encrypt_secret(master, openrouter_api_key)
            key_masked = mask_secret(openrouter_api_key)
            key_updated_at = datetime.now(UTC)

        self._cfg_store.put(
            EgressConfigRecord(
                env=self._s.app_env,
                data_egress_policy=data_egress_policy,
                extractor_model=extractor_model,
                openrouter_key_enc=key_enc,
                openrouter_key_masked=key_masked,
                openrouter_key_updated_at=key_updated_at,
                updated_by=actor,
            )
        )
        self._apply_egress_live(data_egress_policy, extractor_model)
        self._audit(
            "egress_config_update",
            {
                "data_egress_policy": data_egress_policy,
                "extractor_model": extractor_model,
                "openrouter_key_updated": bool(openrouter_api_key),
            },
            started=started,
            actor=actor,
        )
        return self.get_egress_config()

    def _apply_egress_live(self, policy: str, model: str) -> None:
        """Ap dung ngay len EgressFilter + extractor dang chay."""
        extra: set[str] = set()
        if policy == "cloud_zdr":
            from odoo_governed.extract.openrouter import EGRESS_ALLOWED_HOSTS

            extra = set(EGRESS_ALLOWED_HOSTS)
        self._egress.set_policy(policy, extra_hosts=extra)
        if self._s.extractor_provider == "openrouter" and self._set_extractor is not None:
            from odoo_governed.extract.openrouter import OpenRouterExtractor

            api_key = resolve_openrouter_key(self._s, self._cfg_store)
            extractor = OpenRouterExtractor(
                api_key=api_key,
                model=model,
                base_url=self._s.extractor_base_url,
                egress=self._egress,
            )
            self._set_extractor(extractor)
            self._audit_logger.set_egress_provider(self._egress.check_provider(extractor.provider_name))

    def test_zdr(self, *, actor: str = ADMIN_ACTOR) -> dict[str, Any]:
        started = time.monotonic()
        if self._egress.policy == "local_only":
            result = {
                "ok": False,
                "model": resolve_egress_config(self._s, self._cfg_store).extractor_model,
                "provider_zdr": True,
                "data_collection": "deny",
                "error": "Blocked: switch DATA_EGRESS_POLICY to cloud_zdr first",
            }
            self._audit(
                "egress_test_zdr",
                {"result": "blocked_local_only"},
                decision="DENY",
                status="BLOCKED",
                deny_reason=str(result["error"]),
                started=started,
                actor=actor,
            )
            return result
        cfg = resolve_egress_config(self._s, self._cfg_store)
        try:
            api_key = resolve_openrouter_key(self._s, self._cfg_store)
        except GovernedError as exc:
            self._audit(
                "egress_test_zdr",
                {"result": "key_error"},
                decision="DENY",
                status="BLOCKED",
                deny_reason=exc.message,
                started=started,
                actor=actor,
            )
            return {
                "ok": False,
                "model": cfg.extractor_model,
                "provider_zdr": True,
                "data_collection": "deny",
                "error": exc.message,
            }
        if not api_key:
            self._audit(
                "egress_test_zdr",
                {"result": "no_key"},
                decision="DENY",
                status="BLOCKED",
                deny_reason="chua co OPENROUTER_API_KEY",
                started=started,
                actor=actor,
            )
            return {
                "ok": False,
                "model": cfg.extractor_model,
                "provider_zdr": True,
                "data_collection": "deny",
                "error": "Chua cau hinh OPENROUTER_API_KEY",
            }
        result = test_zdr_connection(
            api_key=api_key,
            model=cfg.extractor_model or self._s.extractor_model,
            base_url=self._s.extractor_base_url,
            egress=self._egress,
            transport=self._zdr_transport,
        )
        self._audit(
            "egress_test_zdr",
            {"ok": result.get("ok"), "latency_ms": result.get("latency_ms")},
            decision="ALLOW" if result.get("ok") else "DENY",
            status="SUCCESS" if result.get("ok") else "ERROR",
            deny_reason=str(result["error"]) if result.get("error") else None,
            started=started,
            actor=actor,
        )
        return result

    # ---------- sandbox reset ----------

    @staticmethod
    def _default_reset(settings: Settings, odoo_env: str | None) -> int:
        from odoo_governed.cli.demo import demo_reset

        return demo_reset(settings, odoo_env=odoo_env)

    def sandbox_reset(self, *, actor: str = ADMIN_ACTOR) -> dict[str, Any]:
        started = time.monotonic()
        odoo_env: str | None = None
        if self._adapter is not None:
            try:
                odoo_env = self._adapter.get_governed_env()
            except Exception:
                odoo_env = None
        ok, reason = demo_reset_allowed(self._s.app_env, odoo_env, self._s.prod_lock)
        if not ok:
            self._audit(
                "sandbox_reset",
                {"requested": True},
                decision="DENY",
                status="BLOCKED",
                deny_reason=reason,
                error_code="ENV_LOCKED",
                started=started,
                actor=actor,
            )
            raise GovernedError(ErrorCode.POLICY_VIOLATION, f"ENV_LOCKED: {reason}")
        code = self._reset_fn(self._s, odoo_env)
        self._audit(
            "sandbox_reset",
            {"exit_code": code},
            decision="ALLOW",
            status="SUCCESS" if code == 0 else "ERROR",
            started=started,
            actor=actor,
        )
        if code != 0:
            raise GovernedError(ErrorCode.INTERNAL_ERROR, f"demo reset exit code {code}")
        return {"ok": True, "message": "Demo sandbox da reset"}

    # ---------- policy preview ----------

    def policy_preview(self) -> dict[str, Any]:
        """Ma tran quyen theo role cho live preview khi tao key."""
        if self._policy is None:
            return {"roles": {}}
        out: dict[str, Any] = {}
        for role in ROLES:
            preview = self._policy.policy_preview(role, self._s.app_env)
            out[role] = preview
        return {"roles": out}

    # ---------- helpers ----------

    def export_filename_env(self) -> str:
        return self._s.app_env

    def _base_host(self) -> str:
        return urlparse(self._s.extractor_base_url).hostname or ""
