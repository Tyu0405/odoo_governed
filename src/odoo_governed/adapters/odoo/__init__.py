"""Odoo adapter: JSON-2 API (Odoo 19) + allowlist cung + env handshake."""

from odoo_governed.adapters.odoo.allowlist import (
    FORBIDDEN_METHODS,
    READ_ALLOWLIST,
    WRITE_ALLOWLIST,
    assert_read_allowed,
    assert_write_allowed,
)
from odoo_governed.adapters.odoo.client import FakeOdooTransport, OdooAdapter, OdooTransport
from odoo_governed.adapters.odoo.env_guard import verify_environment

__all__ = [
    "FORBIDDEN_METHODS",
    "READ_ALLOWLIST",
    "WRITE_ALLOWLIST",
    "FakeOdooTransport",
    "OdooAdapter",
    "OdooTransport",
    "assert_read_allowed",
    "assert_write_allowed",
    "verify_environment",
]
