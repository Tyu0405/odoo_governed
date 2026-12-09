"""Test addon governed_service - chay bang: odoo --test-tags governed_service.

Can module 'account' voi journal + tai khoan toi thieu (xem
sandbox/scripts/seed_lib.py::ensure_accounting).
"""

from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install", "governed_service")
class TestGovernedSecurity(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.svc = cls.env.ref("governed_service.user_svc_odoo_governed")
        cls.svc_env = cls.env(user=cls.svc)
        cls.tag = cls.env.ref("governed_service.tag_ai_draft")

    def test_marker_fail_closed(self):
        # Addon KHONG duoc ship marker 'sandbox': governed.env chi do
        # seed script dat sau khi kiem chung moi truong (GOV_SET_MARKER=1).
        # Neu data xml lai ship 'sandbox', addon cai len Odoo that se lo
        # qua startup handshake -> test nay chan regression do.
        rec = self.env.ref("governed_service.param_governed_env", raise_if_not_found=False)
        self.assertFalse(rec)
        # svc van doc duoc marker (neu da duoc seed dat) - khong AccessError.
        self.svc_env["ir.config_parameter"].get_param("governed.env")

    def test_svc_in_group(self):
        grp = self.env.ref("governed_service.group_governed_service")
        self.assertIn(grp, self.svc.group_ids)
        self.assertIn(self.env.ref("base.group_user"), self.svc.group_ids)

    def test_cannot_create_partner(self):
        with self.assertRaises(AccessError):
            self.svc_env["res.partner"].create({"name": "hack"})

    def test_cannot_write_partner(self):
        p = self.env["res.partner"].create({"name": "p1"})
        with self.assertRaises(AccessError):
            self.svc_env["res.partner"].browse(p.id).write({"name": "p2"})

    def test_lead_requires_ai_draft_tag(self):
        with self.assertRaises(AccessError):
            self.svc_env["crm.lead"].create({"name": "no tag"})
        lead = self.svc_env["crm.lead"].create({"name": "tagged", "tag_ids": [(4, self.tag.id)]})
        self.assertIn(self.tag, lead.tag_ids)

    def test_cannot_unlink_lead(self):
        lead = self.env["crm.lead"].create({"name": "t", "tag_ids": [(4, self.tag.id)]})
        with self.assertRaises(AccessError):
            self.svc_env["crm.lead"].browse(lead.id).unlink()

    def test_cannot_write_config_parameter(self):
        with self.assertRaises(AccessError):
            self.svc_env["ir.config_parameter"].set_param("governed.env", "prod")

    def test_cannot_write_users(self):
        # Odoo cho phep user tu sua field profile cua chinh minh
        # (SELF_WRITEABLE_FIELDS) - do do test write len user KHAC.
        admin = self.env.ref("base.user_admin")
        with self.assertRaises(AccessError):
            self.svc_env["res.users"].browse(admin.id).write({"name": "x"})

    def test_cannot_create_user(self):
        with self.assertRaises(AccessError):
            self.svc_env["res.users"].create({"login": "hax", "name": "x"})

    def test_message_post_note_only(self):
        lead = self.env["crm.lead"].create({"name": "t", "tag_ids": [(4, self.tag.id)]})
        msg = (
            self.svc_env["crm.lead"]
            .browse(lead.id)
            .message_post(
                body="<p>note</p>",
                message_type="comment",
                subtype_xmlid="mail.mt_note",
                partner_ids=[],
            )
        )
        self.assertTrue(msg)
