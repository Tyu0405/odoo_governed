"""Startup Environment Handshake - Fail-Fast Guard (FR-ENV-01, TC-ENV-01).

Kiem tra khop:
- APP_ENV == odoo.ir.config_parameter['governed.env']
- transport.db_name() == EXPECTED_ODOO_DB

Bat ky dieu kien nao sai -> EnvMismatchFatal (ENV_MISMATCH_FATAL), exit != 0.
"""

from __future__ import annotations

from odoo_governed.adapters.odoo.client import OdooAdapter
from odoo_governed.errors import EnvMismatchFatal


def verify_environment(
    *,
    app_env: str,
    expected_odoo_db: str,
    adapter: OdooAdapter,
) -> None:
    """Raise EnvMismatchFatal neu moi truong khong khop; None neu OK."""
    governed_env = adapter.get_governed_env()
    actual_db = adapter.db_name()

    if governed_env is None:
        raise EnvMismatchFatal(
            "Thieu ir.config_parameter 'governed.env' tren Odoo",
            detail={"expected_env": app_env, "actual_db": actual_db},
        )
    if governed_env != app_env:
        raise EnvMismatchFatal(
            f"APP_ENV='{app_env}' khong khop governed.env='{governed_env}' tren Odoo",
            detail={
                "expected_env": app_env,
                "odoo_governed_env": governed_env,
                "actual_db": actual_db,
            },
        )
    if actual_db != expected_odoo_db:
        raise EnvMismatchFatal(
            f"DB Odoo '{actual_db}' khong khop EXPECTED_ODOO_DB='{expected_odoo_db}'",
            detail={
                "expected_env": app_env,
                "odoo_governed_env": governed_env,
                "expected_db": expected_odoo_db,
                "actual_db": actual_db,
            },
        )
