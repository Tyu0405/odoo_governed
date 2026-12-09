"""Check tinh cau hinh compose (hardening + loi bind address).

Bat regression BLOCKER: MCP_HOST=127.0.0.1 trong container khien cong
publish 127.0.0.1:8000:8000 khong toi duoc service, con healthcheck
loopback trong container van xanh va che loi.
"""

from __future__ import annotations

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
PROD = yaml.safe_load((REPO_ROOT / "deploy" / "compose.prod.yml").read_text(encoding="utf-8"))
SANDBOX = yaml.safe_load((REPO_ROOT / "deploy" / "compose.sandbox.yml").read_text(encoding="utf-8"))


def _env(compose: dict, service: str) -> dict:
    return dict(compose["services"][service].get("environment") or {})


def test_prod_mcp_binds_all_interfaces_inside_container() -> None:
    host = _env(PROD, "mcp").get("MCP_HOST")
    assert host == "0.0.0.0", (  # noqa: S104
        f"MCP_HOST={host}: bind loopback trong container khien cong publish khong toi duoc"
    )


def test_prod_mcp_publishes_loopback_only() -> None:
    ports = PROD["services"]["mcp"].get("ports") or []
    assert ports, "mcp phai publish cong cho reverse proxy/host"
    for p in ports:
        assert str(p).startswith("127.0.0.1:"), f"cong publish phai chi loopback host: {p}"


def test_prod_healthcheck_probes_non_loopback() -> None:
    """Healthcheck phai probe IP container - khong duoc probe loopback trong
    container (loopback xanh ngay ca khi app bind 127.0.0.1 = loi publish)."""
    test_cmd = " ".join(map(str, PROD["services"]["mcp"]["healthcheck"]["test"]))
    assert "healthz" in test_cmd
    assert "http://127.0.0.1" not in test_cmd and "localhost" not in test_cmd


def test_prod_db_port_not_published() -> None:
    assert not PROD["services"]["gov-db"].get("ports"), "DB khong duoc mo cong"


def test_prod_mcp_hardening_basics() -> None:
    mcp = PROD["services"]["mcp"]
    assert mcp.get("read_only") is True
    assert "ALL" in (mcp.get("cap_drop") or [])
    assert any("no-new-privileges" in s for s in mcp.get("security_opt") or [])
    assert str(mcp.get("user", "")).split(":")[0] not in ("", "0", "root")
    assert mcp.get("healthcheck"), "mcp can healthcheck"
    assert mcp["deploy"]["resources"]["limits"]["memory"]


def test_sandbox_mcp_binds_all_interfaces() -> None:
    assert _env(SANDBOX, "mcp").get("MCP_HOST") == "0.0.0.0"  # noqa: S104
    test_cmd = " ".join(map(str, SANDBOX["services"]["mcp"]["healthcheck"]["test"]))
    assert "http://127.0.0.1" not in test_cmd and "localhost" not in test_cmd


def test_sandbox_extra_addons_mount_is_opt_in() -> None:
    """P4-3: mount addon ngoai qua ODOO_EXTRA_ADDONS_PATH - mac dinh rong.

    Thu muc mount phai nam TRONG --addons-path cua odoo service de Odoo
    thay duoc module khi cai/chay.
    """
    odoo = SANDBOX["services"]["odoo"]
    vols = [str(v) for v in odoo.get("volumes") or []]
    extra = [v for v in vols if "extra-addons-ext" in v]
    assert extra, "thieu mount /mnt/extra-addons-ext"
    assert "ODOO_EXTRA_ADDONS_PATH" in extra[0]
    assert "empty-addons" in extra[0], "mac dinh phai tro vao thu muc rong"
    assert extra[0].endswith(":ro"), "mount addon ngoai phai read-only"
    cmd = " ".join(map(str, odoo.get("command") or []))
    assert "--addons-path" in cmd
    assert "/mnt/extra-addons" in cmd and "/mnt/extra-addons-ext" in cmd
