"""GovernedKernel: pipeline moi loi goi tool.

auth -> kill switch -> policy -> rate limit -> tool -> audit.
Moi response co `env` va `trace_id` (FR-ENV-02). Fail-closed by default.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from odoo_governed.audit.logger import AuditLogger, new_trace_id
from odoo_governed.auth.context import CallerContext
from odoo_governed.auth.provider import AuthProvider
from odoo_governed.config import Settings
from odoo_governed.errors import ErrorCode, GovernedError
from odoo_governed.policy.engine import PolicyEngine
from odoo_governed.policy.killswitch import KillSwitch
from odoo_governed.policy.rate_limit import RateLimiter
from odoo_governed.server.contracts import TOOL_CONTRACTS


@dataclass
class HandlerResult:
    """Ket qua mot tool handler truoc khi dong goi thanh ToolResponse."""

    data: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    citations: list[str] = field(default_factory=list)
    odoo_model: str | None = None
    odoo_record_id: int | None = None


Handler = Callable[[CallerContext, dict[str, Any]], HandlerResult]


class GovernedKernel:
    """Trung tam dispatch co kiem soat; khong phu thuoc transport MCP."""

    def __init__(
        self,
        *,
        settings: Settings,
        auth: AuthProvider,
        policy: PolicyEngine,
        killswitch: KillSwitch,
        rate_limiter: RateLimiter,
        audit: AuditLogger,
        handlers: dict[str, Handler],
    ) -> None:
        self._settings = settings
        self._auth = auth
        self._policy = policy
        self._ks = killswitch
        self._rl = rate_limiter
        self._audit = audit
        self._handlers = handlers

    # ---------- helpers ----------

    def _envelope(self, trace_id: str) -> dict[str, Any]:
        return {
            "ok": True,
            "env": self._settings.app_env,
            "trace_id": trace_id,
            "data": {},
            "warnings": [],
            "citations": [],
            "error": None,
        }

    def _write_audit(
        self,
        *,
        trace_id: str,
        caller: CallerContext | None,
        tool_name: str,
        tier: str,
        args: dict[str, Any],
        decision: str,
        status: str,
        started: float,
        deny_reason: str | None = None,
        error_code: str | None = None,
        odoo_model: str | None = None,
        odoo_record_id: int | None = None,
        citations: list[str] | None = None,
    ) -> None:
        self._audit.record(
            trace_id=trace_id,
            env=self._settings.app_env,
            caller_id=caller.caller_id if caller else "anonymous",
            caller_role=caller.role if caller else "none",
            tool_name=tool_name,
            tool_tier=tier,
            args=args,
            policy_decision=decision,
            status=status,
            started_monotonic=started,
            deny_reason=deny_reason,
            error_code=error_code,
            odoo_model=odoo_model,
            odoo_record_id=odoo_record_id,
            citations_used=[{"ref": c} for c in citations or []],
        )

    def _deny(
        self,
        env_resp: dict[str, Any],
        code: str,
        reason: str,
    ) -> dict[str, Any]:
        env_resp["ok"] = False
        env_resp["error"] = {"code": code, "message": reason}
        return env_resp

    # ---------- main entry ----------

    def invoke(
        self,
        *,
        api_key: str,
        tool_name: str,
        args: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Chay pipeline day du cho 1 loi goi tool."""
        started = time.monotonic()
        trace_id = new_trace_id()
        resp = self._envelope(trace_id)
        args = dict(args or {})

        contract = TOOL_CONTRACTS.get(tool_name)
        handler = self._handlers.get(tool_name)
        if contract is None or handler is None:
            resp = self._deny(resp, ErrorCode.VALIDATION_ERROR, f"Tool '{tool_name}' khong ton tai")
            self._write_audit(
                trace_id=trace_id,
                caller=None,
                tool_name=tool_name,
                tier="unknown",
                args=args,
                decision="DENY",
                status="BLOCKED",
                started=started,
                error_code=ErrorCode.VALIDATION_ERROR,
                deny_reason="unknown tool",
            )
            return resp

        # ---- 1. AuthN -> CallerContext ----
        try:
            caller = self._auth.resolve(api_key, self._settings.app_env)
        except GovernedError as exc:
            resp = self._deny(resp, exc.code, exc.message)
            self._write_audit(
                trace_id=trace_id,
                caller=None,
                tool_name=tool_name,
                tier=contract.tier,
                args=args,
                decision="DENY",
                status="BLOCKED",
                started=started,
                error_code=exc.code,
                deny_reason=exc.message,
            )
            return resp

        # ---- 2. Kill switch ----
        verdict = self._ks.evaluate(tool_name, contract.tier, caller.env)
        if not verdict.allowed:
            resp = self._deny(resp, ErrorCode.KILL_SWITCH_ACTIVE, verdict.reason or verdict.flag_key)
            self._write_audit(
                trace_id=trace_id,
                caller=caller,
                tool_name=tool_name,
                tier=contract.tier,
                args=args,
                decision="KILL_SWITCH_BLOCKED",
                status="BLOCKED",
                started=started,
                error_code=ErrorCode.KILL_SWITCH_ACTIVE,
                deny_reason=verdict.reason or verdict.flag_key,
            )
            return resp

        # ---- 3. Policy RBAC + rate limit ----
        decision = self._policy.check(caller.role, tool_name, caller.env)
        if not decision.allowed:
            resp = self._deny(resp, ErrorCode.RBAC_FORBIDDEN, decision.reason)
            self._write_audit(
                trace_id=trace_id,
                caller=caller,
                tool_name=tool_name,
                tier=contract.tier,
                args=args,
                decision="DENY",
                status="BLOCKED",
                started=started,
                error_code=ErrorCode.RBAC_FORBIDDEN,
                deny_reason=decision.reason,
            )
            return resp

        if not self._rl.check(caller.caller_id, contract.tier):
            msg = f"Vuot rate limit {self._rl.limit_for(contract.tier)}/phut cho tier {contract.tier}"
            resp = self._deny(resp, ErrorCode.POLICY_VIOLATION, msg)
            self._write_audit(
                trace_id=trace_id,
                caller=caller,
                tool_name=tool_name,
                tier=contract.tier,
                args=args,
                decision="DENY",
                status="BLOCKED",
                started=started,
                error_code=ErrorCode.POLICY_VIOLATION,
                deny_reason=msg,
            )
            return resp

        # ---- 3b. Validate input schema ----
        try:
            validated = contract.input_model.model_validate(args) if contract.input_model else None
        except ValidationError as exc:
            resp = self._deny(resp, ErrorCode.VALIDATION_ERROR, str(exc)[:500])
            self._write_audit(
                trace_id=trace_id,
                caller=caller,
                tool_name=tool_name,
                tier=contract.tier,
                args=args,
                decision="DENY",
                status="BLOCKED",
                started=started,
                error_code=ErrorCode.VALIDATION_ERROR,
                deny_reason="input schema vi pham",
            )
            return resp

        # ---- 4. Tool handler ----
        call_args = dict(validated.model_dump() if validated else args)
        call_args["_redacted_fields"] = list(decision.redacted_fields)
        try:
            result = handler(caller, call_args)
        except GovernedError as exc:
            resp = self._deny(resp, exc.code, exc.message)
            if exc.detail:
                resp["data"] = exc.detail
            self._write_audit(
                trace_id=trace_id,
                caller=caller,
                tool_name=tool_name,
                tier=contract.tier,
                args=args,
                decision="ALLOW",
                status="BLOCKED",
                started=started,
                error_code=exc.code,
                deny_reason=exc.message,
                odoo_model=exc.detail.get("odoo_model") if exc.detail else None,
            )
            return resp
        except Exception as exc:
            resp = self._deny(resp, ErrorCode.INTERNAL_ERROR, "Loi noi bo")
            self._write_audit(
                trace_id=trace_id,
                caller=caller,
                tool_name=tool_name,
                tier=contract.tier,
                args=args,
                decision="ALLOW",
                status="ERROR",
                started=started,
                error_code=ErrorCode.INTERNAL_ERROR,
                deny_reason=str(exc)[:300],
            )
            return resp

        # ---- 5. Audit + response ----
        resp["data"] = result.data
        resp["warnings"] = result.warnings
        resp["citations"] = result.citations
        self._write_audit(
            trace_id=trace_id,
            caller=caller,
            tool_name=tool_name,
            tier=contract.tier,
            args=args,
            decision="ALLOW",
            status="SUCCESS",
            started=started,
            odoo_model=result.odoo_model,
            odoo_record_id=result.odoo_record_id,
            citations=result.citations,
        )
        return resp
