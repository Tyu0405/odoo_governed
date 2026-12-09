# governed_guard.py - chan cung moi method doi trang thai / gui email
# cho tai khoan dich vu svc_odoo_governed (Defense in Depth - SRS 7.1, 4.3).
#
# Tai sao can Python guard: ir.rule chi chan theo trang thai HANH GHI truoc
# khi ghi, nen khong chan duoc method chuyen trang thai (action_post,
# action_confirm viet len ban draft van hop le theo rule). ACL cung khong
# phan biet duoc "write binh thuong" vs "write doi state". Vi vay chan o
# tang method + write() cho nhom group_governed_service.
#
# Chan 2 lop:
# 1. Method guard: cac method trong SRS 4.3 forbidden list -> AccessError.
# 2. Write/create guard: bat ky duong nao set `state` sang gia tri khac
#    'draft' (ke ca write thuong, lo tron method guard) -> AccessError.
#
# Chi ap dung cho user thuoc group_governed_service; user nhan su that khong
# bi anh huong.

from odoo.exceptions import AccessError

from odoo import api, models

SVC_LOGIN = "svc_odoo_governed"
MSG = (
    "svc_odoo_governed la tai khoan AI draft-only: cam chuyen trang thai, "
    "cam confirm/post/cancel/payment/gui email (SRS 4.3)."
)


def _is_governed_service(env):
    """True khi caller thuc su la svc_odoo_governed qua cua JSON-2.

    KHONG dung has_group: env.su (sudo cua code noi bo Odoo, vd ham he thong
    chay trong luong do svc khoi tao nhu message_post) van tra group cua user
    va se chan nham. env.su == True nghia la lenh tu code noi bo -> bo qua
    guard (caller JSON-2 khong bao gio co env.su).
    """
    if env.su:
        return False
    return env.user.login == SVC_LOGIN


class GovernedAccountMove(models.Model):
    _inherit = "account.move"

    def _governed_deny(self):
        if _is_governed_service(self.env):
            raise AccessError(MSG)

    # --- Method guard (SRS 4.3) ---
    def action_post(self):
        self._governed_deny()
        return super().action_post()

    def button_cancel(self):
        self._governed_deny()
        return super().button_cancel()

    def button_draft(self):
        self._governed_deny()
        return super().button_draft()

    def action_register_payment(self):
        self._governed_deny()
        return super().action_register_payment()

    # --- Write/create guard: state chi duoc la 'draft' ---
    def write(self, vals):
        if _is_governed_service(self.env) and vals.get("state") not in (None, "draft"):
            raise AccessError(MSG)
        return super().write(vals)

    @api.model_create_multi
    def create(self, vals_list):
        if _is_governed_service(self.env):
            for vals in vals_list:
                if vals.get("state") not in (None, "draft"):
                    raise AccessError(MSG)
        return super().create(vals_list)


class GovernedSaleOrder(models.Model):
    _inherit = "sale.order"

    def _governed_deny(self):
        if _is_governed_service(self.env):
            raise AccessError(MSG)

    # --- Method guard (SRS 4.3) ---
    def action_confirm(self):
        self._governed_deny()
        return super().action_confirm()

    def action_quotation_send(self):
        self._governed_deny()
        return super().action_quotation_send()

    def action_cancel(self):
        self._governed_deny()
        return super().action_cancel()

    # --- Write/create guard: state chi duoc la 'draft' ---
    def write(self, vals):
        if _is_governed_service(self.env) and vals.get("state") not in (None, "draft"):
            raise AccessError(MSG)
        return super().write(vals)

    @api.model_create_multi
    def create(self, vals_list):
        if _is_governed_service(self.env):
            for vals in vals_list:
                if vals.get("state") not in (None, "draft"):
                    raise AccessError(MSG)
        return super().create(vals_list)


class GovernedCrmLead(models.Model):
    _inherit = "crm.lead"

    def _governed_deny(self):
        if _is_governed_service(self.env):
            raise AccessError(MSG)

    # --- Method guard: svc khong duoc dong/mo lead (SRS 4.3) ---
    def action_set_won(self):
        self._governed_deny()
        return super().action_set_won()

    def action_set_lost(self):
        self._governed_deny()
        return super().action_set_lost()

    def action_set_automated_probability(self):
        self._governed_deny()
        return super().action_set_automated_probability()

    # --- Write guard: khong duoc day lead sang stage won qua write thuong ---
    def write(self, vals):
        if _is_governed_service(self.env) and "stage_id" in vals:
            stage = self.env["crm.stage"].browse(vals["stage_id"])
            if stage.is_won:
                raise AccessError(MSG)
        return super().write(vals)
