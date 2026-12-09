# governed_admin_client.py - client server-to-server toi /admin/api/* cua
# odoo_governed.
#
# Contract (worker doi phia odoo_governed):
# - Moi request mang header `Authorization: Bearer <ADMIN_API_KEY>` va
#   `X-Governed-Actor: <login user Odoo dang thao tac>`; server so sanh key
#   bang hmac.compare_digest.
# - Response JSON: {"ok": true, "data": ...} hoac {"ok": false,
#   "error": {"code": ..., "message": ...}}. Endpoint export tra binary gzip
#   kem header X-Export-Manifest.
#
# Bao mat:
# - ADMIN_API_KEY KHONG BAO GIO dua vao response, log, hay traceback message
#   tra ve client. Field nhay cam (odoo_api_key, openrouter_api_key) chi
#   truyen di trong payload, khong doc lai, khong log.
# - Cau hinh: ir.config_parameter `governed_admin.base_url` /
#   `governed_admin.api_key`, fallback bien moi truong
#   GOVERNED_ADMIN_BASE_URL / GOVERNED_ADMIN_API_KEY. Khuyen nghi env cho
#   key vi ir.config_parameter doc duoc boi internal user.
# - Fail-closed: thieu key/url -> UserError, khong gui request nao.

import base64
import json
import logging
import os

import requests
from odoo.exceptions import UserError

from odoo import _, models

_logger = logging.getLogger(__name__)

PARAM_BASE_URL = "governed_admin.base_url"
PARAM_API_KEY = "governed_admin.api_key"
ENV_BASE_URL = "GOVERNED_ADMIN_BASE_URL"
ENV_API_KEY = "GOVERNED_ADMIN_API_KEY"
DEFAULT_BASE_URL = "http://mcp:8000"  # service `mcp` trong deploy/compose.sandbox.yml
DEFAULT_TIMEOUT_S = 15.0
LONG_TIMEOUT_S = 120.0  # sandbox reset / cold export co the cham


class GovernedAdminClient(models.AbstractModel):
    _name = "governed.admin.client"
    _description = "Server-to-server client toi /admin/api/* cua odoo_governed"

    # ---------- cau hinh ----------

    def _config_value(self, param_key: str, env_key: str, default: str = "") -> str:
        value = self.env["ir.config_parameter"].sudo().get_param(param_key) or os.environ.get(env_key, "")
        return (value or default).strip()

    def _base_url(self) -> str:
        url = self._config_value(PARAM_BASE_URL, ENV_BASE_URL, DEFAULT_BASE_URL).rstrip("/")
        if not url:
            raise UserError(_("Chua cau hinh governed_admin.base_url / GOVERNED_ADMIN_BASE_URL."))
        return url

    def _api_key(self) -> str:
        key = self._config_value(PARAM_API_KEY, ENV_API_KEY)
        if not key:
            raise UserError(
                _(
                    "Chua cau hinh ADMIN_API_KEY cho Governed Admin - dat env "
                    "GOVERNED_ADMIN_API_KEY hoac ir.config_parameter governed_admin.api_key."
                )
            )
        return key

    def _headers(self) -> dict:
        # X-Governed-Actor = login cua user Odoo dang thao tac; odoo_governed
        # ghi no vao audit_logs (audit 100%).
        return {
            "Authorization": f"Bearer {self._api_key()}",
            "X-Governed-Actor": self.env.user.login or "",
            "Accept": "application/json",
        }

    # ---------- HTTP ----------

    def call_api(
        self,
        method: str,
        path: str,
        params: dict | None = None,
        payload: dict | None = None,
        timeout: float = DEFAULT_TIMEOUT_S,
    ) -> dict:
        """GET/POST/PUT toi {base_url}{path}; tra phan `data` cua response.

        UserError khi: khong ket noi duoc, HTTP loi, hoac ok=false.
        Khong log payload/params (co the chua field nhay cam).
        """
        url = self._base_url() + path
        try:
            resp = requests.request(
                method,
                url,
                params=params,
                json=payload,
                headers=self._headers(),
                timeout=timeout,
            )
        except requests.RequestException as exc:
            _logger.warning("governed_admin: %s %s khong ket noi duoc (%s)", method, path, type(exc).__name__)
            raise UserError(_("Khong ket noi duoc odoo_governed: %s", type(exc).__name__)) from exc
        return self._parse_json(resp, method, path)

    def call_export(self, ts_from: str, ts_to: str) -> dict:
        """POST /admin/api/audit-logs/export -> {filename, data_b64, manifest}."""
        path = "/admin/api/audit-logs/export"
        url = self._base_url() + path
        try:
            resp = requests.post(
                url,
                json={"from": ts_from, "to": ts_to},
                headers=self._headers(),
                timeout=LONG_TIMEOUT_S,
            )
        except requests.RequestException as exc:
            raise UserError(_("Khong ket noi duoc odoo_governed: %s", type(exc).__name__)) from exc
        if resp.status_code != 200 or not resp.content:
            self._parse_json(resp, "POST", path)  # raise UserError voi message server
            raise UserError(_("Export audit tra response rong (HTTP %s)", resp.status_code))
        manifest = {}
        raw_manifest = resp.headers.get("X-Export-Manifest")
        if raw_manifest:
            try:
                manifest = json.loads(raw_manifest)
            except ValueError:
                manifest = {}
        return {
            "filename": self._export_filename(resp),
            "data_b64": base64.b64encode(resp.content).decode("ascii"),
            "manifest": manifest,
        }

    @staticmethod
    def _export_filename(resp) -> str:
        cd = resp.headers.get("Content-Disposition", "")
        if "filename=" in cd:
            name = cd.split("filename=", 1)[1].strip().strip('"').split(";")[0].strip()
            # Chi giu ten file - bo moi ky tu duong dan phong header bi lam dung.
            return name.replace("/", "_").replace("\\", "_")
        return "audit_export.jsonl.gz"

    def _parse_json(self, resp, method: str, path: str) -> dict:
        if resp.status_code != 200:
            message = f"HTTP {resp.status_code}"
            code = "HTTP_ERROR"
            try:
                err = (resp.json() or {}).get("error") or {}
                code = err.get("code") or code
                message = err.get("message") or message
            except ValueError:
                pass
            _logger.warning("governed_admin: %s %s -> %s (%s)", method, path, resp.status_code, code)
            raise UserError(_("odoo_governed tra loi %(code)s: %(message)s", code=code, message=message))
        try:
            body = resp.json()
        except ValueError as exc:
            raise UserError(
                _("odoo_governed tra response khong phai JSON (HTTP %s)", resp.status_code)
            ) from exc
        if not isinstance(body, dict) or not body.get("ok"):
            err = (body or {}).get("error") or {}
            code = err.get("code") or "ERROR"
            message = err.get("message") or "loi khong xac dinh"
            _logger.warning("governed_admin: %s %s -> ok=false (%s)", method, path, code)
            raise UserError(_("odoo_governed tra loi %(code)s: %(message)s", code=code, message=message))
        data = body.get("data")
        return data if isinstance(data, dict) else {"data": data}
