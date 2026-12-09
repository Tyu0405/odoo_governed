"""Test addon governed_admin - chay ben trong Odoo:

    docker compose -f deploy/compose.sandbox.yml exec odoo \\
        odoo -i governed_admin -d odoo_sandbox --test-tags governed_admin --stop-after-init \\
        --addons-path=/mnt/extra-addons,/mnt/extra-addons-ext

(hoac `-u governed_admin` neu addon da cai). File nay khong duoc repo pytest
thu nhat (testpaths=["tests"]); neu van bi collect (pytest addons/) thi skip
khi khong co odoo.
"""

import os
from unittest.mock import MagicMock, patch

try:
    import pytest

    pytest.importorskip("odoo")  # skip co ly do khi CI khong co Odoo
except ImportError:
    pass  # dang chay trong `odoo --test-tags` (khong co pytest)

from odoo.exceptions import UserError
from odoo.tests import HttpCase, TransactionCase, tagged

MODULE = "odoo.addons.governed_admin.models.governed_admin_client"
PARAM_URL = "governed_admin.base_url"
PARAM_KEY = "governed_admin.api_key"
TEST_KEY = "TEST_ADMIN_KEY_123"
TEST_URL = "http://gov-test:8000"


def _resp(payload, status=200, headers=None, content=b"x"):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = payload
    r.headers = headers or {}
    r.content = content
    return r


def _set_config(env, url=TEST_URL, key=TEST_KEY):
    icp = env["ir.config_parameter"].sudo()
    icp.set_param(PARAM_URL, url)
    icp.set_param(PARAM_KEY, key)


@tagged("post_install", "-at_install", "governed_admin")
class TestGovernedAdminClient(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        _set_config(cls.env)
        cls.client = cls.env["governed.admin.client"]

    def test_bearer_and_actor_headers(self):
        with patch(f"{MODULE}.requests.request") as m:
            m.return_value = _resp({"ok": True, "data": {"env": "sandbox"}})
            out = self.client.call_api("GET", "/admin/api/overview")
        self.assertEqual(out["env"], "sandbox")
        args, kwargs = m.call_args
        self.assertEqual(args[0], "GET")
        self.assertEqual(args[1], f"{TEST_URL}/admin/api/overview")
        headers = kwargs["headers"]
        self.assertEqual(headers["Authorization"], f"Bearer {TEST_KEY}")
        # actor = login cua user Odoo dang thao tac (ghi vao audit_logs)
        self.assertEqual(headers["X-Governed-Actor"], self.env.user.login)
        self.assertGreater(kwargs["timeout"], 0)

    def test_key_khong_lo_trong_response_log(self):
        # 1) response ok -> key (chi o header di) khong xuat hien trong data tra ve
        with patch(f"{MODULE}.requests.request") as m:
            m.return_value = _resp({"ok": True, "data": {"env": "sandbox"}})
            out = self.client.call_api("GET", "/admin/api/overview")
        self.assertNotIn(TEST_KEY, str(out))
        # 2) loi upstream -> UserError khong chua key
        with patch(f"{MODULE}.requests.request") as m:
            m.return_value = _resp(
                {"ok": False, "error": {"code": "AUTH_DENIED", "message": "key sai"}},
                status=401,
            )
            with (
                self.assertLogs(MODULE, level="WARNING") as logs,
                self.assertRaises(UserError) as ctx,
            ):
                self.client.call_api("GET", "/admin/api/overview")
        self.assertIn("AUTH_DENIED", str(ctx.exception))
        self.assertNotIn(TEST_KEY, str(ctx.exception))
        self.assertNotIn(TEST_KEY, "\n".join(logs.output))
        # 3) loi ket noi -> UserError ro rang, khong lo key
        import requests as _req

        with patch(f"{MODULE}.requests.request") as m:
            m.side_effect = _req.ConnectionError("boom")
            with self.assertRaises(UserError) as ctx2:
                self.client.call_api("GET", "/admin/api/overview")
        self.assertIn("Khong ket noi duoc", str(ctx2.exception))
        self.assertNotIn(TEST_KEY, str(ctx2.exception))

    def test_fail_closed_thieu_key(self):
        env = self.env
        env["ir.config_parameter"].sudo().set_param(PARAM_KEY, "")
        try:
            with (
                patch.dict(os.environ, {"GOVERNED_ADMIN_API_KEY": ""}, clear=False),
                self.assertRaises(UserError),
            ):
                self.client.call_api("GET", "/admin/api/overview")
        finally:
            env["ir.config_parameter"].sudo().set_param(PARAM_KEY, TEST_KEY)

    def test_export_tra_binary_b64(self):
        manifest = {"row_count": 7}
        r = _resp(
            None,
            headers={
                "Content-Disposition": 'attachment; filename="audit_sbx.jsonl.gz"',
                "X-Export-Manifest": '{"row_count": 7}',
            },
            content=b"\x1f\x8bgz",
        )
        r.json.side_effect = ValueError("binary")
        with patch(f"{MODULE}.requests.post") as m:
            m.return_value = r
            out = self.client.call_export("2026-01-01T00:00:00+00:00", "2026-01-02T00:00:00+00:00")
        self.assertEqual(out["filename"], "audit_sbx.jsonl.gz")
        self.assertEqual(out["manifest"], manifest)
        import base64

        self.assertEqual(base64.b64decode(out["data_b64"]), b"\x1f\x8bgz")


@tagged("post_install", "-at_install", "governed_admin")
class TestGovernedAdminHttp(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        _set_config(cls.env)
        cls.plain = (
            cls.env["res.users"]
            .with_context(no_reset_password=True)
            .create(
                {
                    "name": "plain governed",
                    "login": "plain_oga",
                    "password": "plain_oga",
                    "group_ids": [(6, 0, [cls.env.ref("base.group_user").id])],
                }
            )
        )

    def _call(self, route, params=None):
        return self.url_open(
            f"/governed_admin/{route}",
            json={"jsonrpc": "2.0", "method": "call", "params": params or {}, "id": 1},
        )

    def test_user_khong_co_group_bi_tu_choi(self):
        self.authenticate("plain_oga", "plain_oga")
        res = self._call("overview")
        body = res.json()
        self.assertIn("error", body)
        self.assertNotIn("result", body)

    def test_menu_chi_hien_cho_group(self):
        menu = self.env.ref("governed_admin.menu_governed_admin_root")
        group = self.env.ref("governed_admin.group_governed_admin")
        self.assertIn(group, menu.group_ids)
        self.assertIn(group, self.env.ref("base.user_admin").group_ids)
        self.assertNotIn(group, self.plain.group_ids)

    def test_overview_ok_actor_dung_key_khong_lo(self):
        self.authenticate("admin", "admin")
        captured = {}

        def fake_request(method, url, **kwargs):
            captured.update(kwargs)
            return _resp({"ok": True, "data": {"env": "sandbox", "handshake_ok": True}})

        with patch(f"{MODULE}.requests.request", side_effect=fake_request):
            res = self._call("overview")
        body = res.json()
        self.assertNotIn("error", body, msg=res.text)
        self.assertEqual(body["result"]["env"], "sandbox")
        headers = captured["headers"]
        # actor la login cua user session Odoo
        self.assertEqual(headers["X-Governed-Actor"], "admin")
        self.assertEqual(headers["Authorization"], f"Bearer {TEST_KEY}")
        # key KHONG xuat hien trong response ve browser
        self.assertNotIn(TEST_KEY, res.text)

    def test_loi_upstream_map_thanh_message(self):
        self.authenticate("admin", "admin")
        with patch(f"{MODULE}.requests.request") as m:
            m.return_value = _resp(
                {"ok": False, "error": {"code": "ENV_LOCKED", "message": "khong phai sandbox"}},
                status=403,
            )
            res = self._call("sandbox_reset")
        body = res.json()
        self.assertIn("error", body)
        self.assertIn("ENV_LOCKED", res.text)
        self.assertNotIn(TEST_KEY, res.text)

    def test_param_khong_phai_so_tra_user_error(self):
        self.authenticate("admin", "admin")
        with patch(f"{MODULE}.requests.request") as m:
            for route, params in (
                ("audit_logs", {"limit": "abc"}),
                ("audit_logs", {"offset": "1.5x"}),
                ("credentials_attach", {"odoo_uid": "khong_so"}),
                ("credentials_attach", {"odoo_uid": -3}),
            ):
                res = self._call(route, params)
                body = res.json()
                self.assertIn("error", body, msg=f"{route} {params}")
                self.assertNotIn("result", body)
                self.assertNotIn(TEST_KEY, res.text)
            # input loi bi chan o controller: khong goi len upstream
            m.assert_not_called()

    def test_limit_va_offset_clamp_hop_ly(self):
        self.authenticate("admin", "admin")
        captured = {}

        def fake_request(method, url, **kwargs):
            captured.update(kwargs)
            return _resp({"ok": True, "data": {"events": [], "total": 0}})

        with patch(f"{MODULE}.requests.request", side_effect=fake_request):
            res = self._call("audit_logs", {"limit": 99999, "offset": -5})
        self.assertNotIn("error", res.json(), msg=res.text)
        self.assertEqual(captured["params"]["limit"], 1000)
        self.assertEqual(captured["params"]["offset"], 0)

    def test_killswitch_reason_bat_buoc_server(self):
        self.authenticate("admin", "admin")
        with patch(f"{MODULE}.requests.request") as m:
            for bad in ("", "abc", "   "):
                body = self._call(
                    "killswitch",
                    {"flag_key": "GLOBAL_READ_ONLY", "is_enabled": True, "reason": bad},
                ).json()
                self.assertIn("error", body, msg=f"reason={bad!r}")
            m.assert_not_called()
            # reason hop le -> di toi upstream dung contract
            m.return_value = _resp({"ok": True, "data": {"flag_key": "GLOBAL_READ_ONLY"}})
            res = self._call(
                "killswitch",
                {"flag_key": "GLOBAL_READ_ONLY", "is_enabled": True, "reason": "bao tri he thong"},
            )
        self.assertNotIn("error", res.json(), msg=res.text)
        self.assertEqual(m.call_args.kwargs["json"]["reason"], "bao tri he thong")
