"""Ngu canh nguoi goi sau khi xac thuc."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

RoleName = Literal["admin", "finance", "sales", "auditor"]

ROLES: tuple[str, ...] = ("admin", "finance", "sales", "auditor")


@dataclass(frozen=True)
class CallerContext:
    """Danh tinh da xac thuc cua mot loi goi MCP tool."""

    caller_id: str
    role: str
    env: str  # 'prod' | 'sandbox'
    scopes: frozenset[str] = field(default_factory=frozenset)
    is_admin: bool = False
