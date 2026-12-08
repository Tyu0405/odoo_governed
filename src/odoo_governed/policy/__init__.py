"""Policy Engine: RBAC theo policy.yaml, rate limit, kill switch (FR-MCP-03/04/06)."""

from odoo_governed.policy.engine import PolicyDecision, PolicyEngine, load_policy
from odoo_governed.policy.killswitch import FlagStore, InMemoryFlagStore, KillSwitch, KillSwitchLevel
from odoo_governed.policy.rate_limit import RateLimiter

__all__ = [
    "FlagStore",
    "InMemoryFlagStore",
    "KillSwitch",
    "KillSwitchLevel",
    "PolicyDecision",
    "PolicyEngine",
    "RateLimiter",
    "load_policy",
]
