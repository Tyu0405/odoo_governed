"""Allowlist CUNG trong code cho model/method/field Odoo.

Defense in Depth - Tang 2: tu choi moi thao tac nam ngoai allowlist,
tuyet doi khong co ham generic execute_kw.
"""

from __future__ import annotations

from odoo_governed.errors import ErrorCode, GovernedError

# Tier 0 Read-Only Allowlist
READ_ALLOWLIST: frozenset[str] = frozenset(
    {
        "res.partner",
        "product.product",
        "product.template",
        "product.pricelist",
        "product.pricelist.item",
        "stock.quant",
        "account.move",
        "account.move.line",
        "account.tax",
        "account.account",
        "res.currency",
        "purchase.order",
        "purchase.order.line",
        "crm.lead",
        "crm.tag",
        "sale.order",
        "sale.order.line",
        "ir.config_parameter",  # chi doc key governed.env
        "ir.attachment",
        "mail.message",
    }
)

# Tier 1 Draft-Only Write Allowlist: CHI tao moi (create) + internal note
# (message_post), khong write/unlink ngoai crm.lead tag ai-draft.
WRITE_ALLOWLIST: dict[str, frozenset[str]] = {
    "account.move": frozenset({"create", "message_post"}),
    "crm.lead": frozenset({"create", "write", "message_post"}),  # write chi tag ai-draft
    "sale.order": frozenset({"create", "message_post"}),
    "ir.attachment": frozenset({"create"}),
    "mail.message": frozenset({"create"}),  # chi subtype mail.mt_note
}

# Tier 2: method bi cam tuyet doi tren moi model
FORBIDDEN_METHODS: frozenset[str] = frozenset(
    {
        "action_post",
        "button_post",
        "action_confirm",
        "action_cancel",
        "button_cancel",
        "button_draft",
        "action_register_payment",
        "action_quotation_send",
        "button_validate",
        "unlink",
        "execute_kw",
        "eval",
        "message_post_email",
        "action_send_mail",
        "_send_mail",
    }
)

# Model khong bao gio duoc cham
FORBIDDEN_MODELS: frozenset[str] = frozenset(
    {
        "res.users",
        "res.groups",
        "ir.rule",
        "ir.model.access",
        "ir.cron",
        "mail.mail",
    }
)

# Truong khong duoc viet tu ben ngoai
# `move_type` luon bi adapter ghi de cung nen khong nam o day;
# `state` tuyet doi cam tu input de khong the tao ban ghi 'posted'/'sale'.
FORBIDDEN_WRITE_FIELDS: frozenset[str] = frozenset({"state"})


def assert_read_allowed(model: str, method: str = "search_read") -> None:
    """Raise POLICY_VIOLATION neu model/method nam ngoai read allowlist."""
    if model in FORBIDDEN_MODELS or model not in READ_ALLOWLIST:
        raise GovernedError(ErrorCode.POLICY_VIOLATION, f"Model '{model}' khong nam trong read allowlist")
    if method in FORBIDDEN_METHODS:
        raise GovernedError(ErrorCode.POLICY_VIOLATION, f"Method '{method}' bi cam tuyet doi")


def assert_write_allowed(model: str, method: str, values: dict | None = None) -> None:
    """Raise POLICY_VIOLATION neu ghi vi pham Draft-Only allowlist."""
    if model in FORBIDDEN_MODELS:
        raise GovernedError(ErrorCode.POLICY_VIOLATION, f"Model '{model}' bi cam truy cap")
    allowed = WRITE_ALLOWLIST.get(model)
    if allowed is None or method not in allowed or method in FORBIDDEN_METHODS:
        raise GovernedError(
            ErrorCode.POLICY_VIOLATION,
            f"Thao tac '{method}' tren '{model}' nam ngoai draft-only allowlist",
        )
    if values:
        bad = FORBIDDEN_WRITE_FIELDS & set(values)
        if bad:
            raise GovernedError(
                ErrorCode.POLICY_VIOLATION,
                f"Truong bi cam ghi tu input: {sorted(bad)}",
            )
