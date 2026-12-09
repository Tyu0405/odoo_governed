"""Policy Engine: ma tran quyen (role x tool x env) tu policies/policy.yaml.

Load va validate luc startup (FR-MCP-03). Mac dinh FAIL-CLOSED: role/tool
khong khai bao -> tu choi.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from odoo_governed.errors import ErrorCode, GovernedError


class RolePolicy(BaseModel):
    """Quyen cua mot role tren mot env."""

    model_config = ConfigDict(extra="forbid")

    allow: list[str] = Field(default_factory=list)
    deny: list[str] = Field(default_factory=list)
    field_redactions: dict[str, list[str]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _no_overlap(self) -> RolePolicy:
        overlap = set(self.allow) & set(self.deny)
        if "*" not in overlap and overlap:
            raise ValueError(f"Tool vua allow vua deny: {sorted(overlap)}")
        return self


class PolicyFile(BaseModel):
    """Cau truc policy.yaml: roles -> env -> RolePolicy."""

    model_config = ConfigDict(extra="forbid")

    version: int = 1
    roles: dict[str, dict[str, RolePolicy]]

    @model_validator(mode="after")
    def _env_keys(self) -> PolicyFile:
        for role, envs in self.roles.items():
            for env in envs:
                if env not in ("prod", "sandbox", "*"):
                    raise ValueError(f"Role {role}: env khong hop le '{env}'")
        return self


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    reason: str = ""
    redacted_fields: tuple[str, ...] = field(default_factory=tuple)


def load_policy(path: str | Path) -> PolicyEngine:
    """Load + validate policy.yaml; raise GovernedError neu file loi (fail-closed)."""
    try:
        raw: Any = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        policy_file = PolicyFile.model_validate(raw)
    except (OSError, ValidationError, ValueError) as exc:
        raise GovernedError(ErrorCode.POLICY_VIOLATION, f"Policy file khong hop le: {exc}") from exc
    return PolicyEngine(policy_file)


class PolicyEngine:
    """Tra loi `role` co duoc goi `tool` tren `env` khong."""

    def __init__(self, policy: PolicyFile) -> None:
        self._policy = policy

    def _role_policy(self, role: str, env: str) -> RolePolicy | None:
        envs = self._policy.roles.get(role)
        if envs is None:
            return None
        return envs.get(env) or envs.get("*")

    def check(self, role: str, tool_name: str, env: str) -> PolicyDecision:
        rp = self._role_policy(role, env)
        if rp is None:
            return PolicyDecision(False, f"Role '{role}' khong co policy cho env '{env}'")
        # deny uu tien tuyet doi
        if tool_name in rp.deny or "*" in rp.deny:
            return PolicyDecision(False, f"Tool '{tool_name}' bi deny cho role '{role}'")
        if "*" in rp.allow or tool_name in rp.allow:
            redacted = tuple(rp.field_redactions.get(tool_name, ()))
            return PolicyDecision(True, redacted_fields=redacted)
        return PolicyDecision(False, f"Tool '{tool_name}' khong nam trong allowlist cua '{role}'")

    def allowed_tools(self, role: str, env: str) -> set[str]:
        rp = self._role_policy(role, env)
        if rp is None:
            return set()
        return set(rp.allow) - set(rp.deny)

    def policy_preview(self, role: str, env: str) -> dict[str, Any]:
        """Live preview quyen cua role cho Admin Console (tao scoped key)."""
        rp = self._role_policy(role, env)
        if rp is None:
            return {"allow": [], "deny": [], "field_redactions": {}}
        return {
            "allow": sorted(set(rp.allow) - set(rp.deny)),
            "deny": sorted(set(rp.deny)),
            "field_redactions": rp.field_redactions,
        }
