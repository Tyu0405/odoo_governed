# governed_admin.py - controller JSON-RPC noi bo cho app Governed Admin.
#
# - auth='user': bat buoc session Odoo; jsonrpc khong co CSRF token theo
#   design (bao ve bang kieu JSON content-type + session auth).
# - Moi route kiem group `governed_admin.group_governed_admin` - menu chi hien
#   voi nhom nay, controller la rao chan thu 2 (defense in depth).
# - Controller khong chua ADMIN_API_KEY va khong tra key nao xuong browser
#   ngoai `plaintext_key` cua POST keys (one-time reveal, theo contract).

from odoo.exceptions import AccessError, UserError
from odoo.http import request

from odoo import http

from ..models.governed_admin_client import LONG_TIMEOUT_S

GROUP_XMLID = "governed_admin.group_governed_admin"

# Gioi han phan trang phia controller (upstream cung gioi han, day la rao chan
# som de loi nhap lieu khong bao gio thanh HTTP 500).
AUDIT_LIMIT_DEFAULT = 200
AUDIT_LIMIT_MAX = 1000

REASON_MIN_LEN = 5


def _client():
    if not request.env.user.has_group(GROUP_XMLID):
        raise AccessError("Chi user thuoc group 'Governed Admin' moi truy cap duoc.")
    return request.env["governed.admin.client"]


def _iso(value) -> str:
    """params co the la False/None trong jsonrpc -> chuan ve chuoi rong."""
    return str(value or "").strip()


def _to_int(value, name, default=None, minimum=None):
    """Parse int cho param jsonrpc; input khong phai so -> UserError ro rang."""
    if value is None or value is False or (isinstance(value, str) and not value.strip()):
        if default is not None:
            return default
        raise UserError(f"{name} bat buoc va phai la so nguyen.")
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise UserError(f"{name} phai la so nguyen (nhan: {value!r}).") from None
    if minimum is not None and n < minimum:
        raise UserError(f"{name} phai >= {minimum}.")
    return n


def _require_reason(reason) -> str:
    reason = _iso(reason)
    if len(reason) < REASON_MIN_LEN:
        raise UserError(f"reason bat buoc, toi thieu {REASON_MIN_LEN} ky tu.")
    return reason


class GovernedAdminController(http.Controller):
    """Cau noi browser <-> /admin/api/* cua odoo_governed (qua client model)."""

    # ---------- Overview & Kill Switch ----------

    @http.route("/governed_admin/overview", type="jsonrpc", auth="user")
    def overview(self):
        return _client().call_api("GET", "/admin/api/overview")

    @http.route("/governed_admin/killswitch", type="jsonrpc", auth="user")
    def killswitch(self, flag_key="", is_enabled=False, reason=""):
        return _client().call_api(
            "POST",
            "/admin/api/killswitch",
            payload={
                "flag_key": _iso(flag_key),
                "is_enabled": bool(is_enabled),
                "reason": _require_reason(reason),
            },
        )

    @http.route("/governed_admin/sandbox_reset", type="jsonrpc", auth="user")
    def sandbox_reset(self):
        return _client().call_api("POST", "/admin/api/sandbox/reset", payload={}, timeout=LONG_TIMEOUT_S)

    # ---------- Audit Log ----------

    @http.route("/governed_admin/audit_logs", type="jsonrpc", auth="user")
    def audit_logs(
        self,
        ts_from="",
        ts_to="",
        decision="",
        tool_name="",
        caller_role="",
        q="",
        limit=200,
        offset=0,
    ):
        params = {
            "from": _iso(ts_from),
            "to": _iso(ts_to),
            "limit": min(
                max(_to_int(limit, "limit", AUDIT_LIMIT_DEFAULT), 1),
                AUDIT_LIMIT_MAX,
            ),
            "offset": max(_to_int(offset, "offset", 0), 0),
        }
        for key, value in (
            ("decision", decision),
            ("tool_name", tool_name),
            ("caller_role", caller_role),
            ("q", q),
        ):
            value = _iso(value)
            if value:
                params[key] = value
        return _client().call_api("GET", "/admin/api/audit-logs", params=params)

    @http.route("/governed_admin/audit_export", type="jsonrpc", auth="user")
    def audit_export(self, ts_from="", ts_to=""):
        return _client().call_export(_iso(ts_from), _iso(ts_to))

    # ---------- Scoped MCP API Keys ----------

    @http.route("/governed_admin/keys_list", type="jsonrpc", auth="user")
    def keys_list(self):
        return _client().call_api("GET", "/admin/api/keys")

    @http.route("/governed_admin/keys_create", type="jsonrpc", auth="user")
    def keys_create(self, caller_id="", caller_role="", expires_at=""):
        return _client().call_api(
            "POST",
            "/admin/api/keys",
            payload={
                "caller_id": _iso(caller_id),
                "caller_role": _iso(caller_role),
                "expires_at": _iso(expires_at) or None,
            },
        )

    @http.route("/governed_admin/keys_revoke", type="jsonrpc", auth="user")
    def keys_revoke(self, key_id="", reason=""):
        key_id = _iso(key_id)
        if not key_id:
            raise UserError("key_id bat buoc")
        return _client().call_api(
            "POST", f"/admin/api/keys/{key_id}/revoke", payload={"reason": _iso(reason)}
        )

    # ---------- Odoo Key Map (user_odoo_credentials) ----------

    @http.route("/governed_admin/credentials_list", type="jsonrpc", auth="user")
    def credentials_list(self):
        return _client().call_api("GET", "/admin/api/credentials")

    @http.route("/governed_admin/credentials_attach", type="jsonrpc", auth="user")
    def credentials_attach(self, scoped_key_id="", odoo_login="", odoo_uid=0, odoo_api_key="", expires_at=""):
        # odoo_api_key chi truyen di server-to-server; khong doc lai, khong log.
        return _client().call_api(
            "PUT",
            "/admin/api/credentials",
            payload={
                "scoped_key_id": _iso(scoped_key_id),
                "odoo_login": _iso(odoo_login),
                "odoo_uid": _to_int(odoo_uid, "odoo_uid", 0, minimum=0),
                "odoo_api_key": _iso(odoo_api_key),
                "expires_at": _iso(expires_at) or None,
            },
        )

    @http.route("/governed_admin/credentials_revoke", type="jsonrpc", auth="user")
    def credentials_revoke(self, scoped_key_id="", reason=""):
        scoped_key_id = _iso(scoped_key_id)
        if not scoped_key_id:
            raise UserError("scoped_key_id bat buoc")
        return _client().call_api(
            "POST",
            f"/admin/api/credentials/{scoped_key_id}/revoke",
            payload={"reason": _iso(reason)},
        )

    # ---------- AI Extractor & Egress ----------

    @http.route("/governed_admin/egress_get", type="jsonrpc", auth="user")
    def egress_get(self):
        return _client().call_api("GET", "/admin/api/egress-config")

    @http.route("/governed_admin/egress_put", type="jsonrpc", auth="user")
    def egress_put(self, data_egress_policy="", extractor_model="", openrouter_api_key=""):
        payload = {
            "data_egress_policy": _iso(data_egress_policy),
            "extractor_model": _iso(extractor_model),
        }
        # Write-only: chi gui khi user nhap key moi; rong = giu key cu.
        if _iso(openrouter_api_key):
            payload["openrouter_api_key"] = _iso(openrouter_api_key)
        return _client().call_api("PUT", "/admin/api/egress-config", payload=payload)

    @http.route("/governed_admin/egress_test_zdr", type="jsonrpc", auth="user")
    def egress_test_zdr(self):
        return _client().call_api("POST", "/admin/api/egress-config/test-zdr", payload={})

    # ---------- Policy preview (live preview khi tao key) ----------

    @http.route("/governed_admin/policy", type="jsonrpc", auth="user")
    def policy(self):
        return _client().call_api("GET", "/admin/api/policy")
