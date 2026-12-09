"""Ma loi chuan hoa cua Governed MCP Server.

Moi tool response tra `error` la mot trong cac ma duoi day.
"""


class ErrorCode:
    """Hang so ma loi tra ve cho MCP client."""

    AUTH_DENIED = "AUTH_DENIED"
    RBAC_FORBIDDEN = "RBAC_FORBIDDEN"
    KILL_SWITCH_ACTIVE = "KILL_SWITCH_ACTIVE"
    POLICY_VIOLATION = "POLICY_VIOLATION"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    DUPLICATE_DETECTED = "DUPLICATE_DETECTED"
    NEEDS_TRIAGE = "NEEDS_TRIAGE"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    RATE_LIMITED = "RATE_LIMITED"
    ODOO_UNAVAILABLE = "ODOO_UNAVAILABLE"
    EXTRACTOR_UNAVAILABLE = "EXTRACTOR_UNAVAILABLE"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class GovernedError(Exception):
    """Loi nghiep vu co ma loi chuan hoa kem theo."""

    def __init__(self, code: str, message: str, *, detail: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail or {}


class EnvMismatchFatal(GovernedError):
    """ENV_MISMATCH_FATAL: cau hinh APP_ENV/DB khong khop voi Odoo that.

    He thong phai fail-fast (exit != 0), khong phuc vu request nao (FR-ENV-01).
    """

    def __init__(self, message: str, *, detail: dict | None = None) -> None:
        super().__init__("ENV_MISMATCH_FATAL", message, detail=detail)


class EgressBlocked(GovernedError):
    """Outbound bi chan boi DATA_EGRESS_POLICY (FR-ENV / D1, TC-SEC-11)."""

    def __init__(self, url: str, policy: str) -> None:
        super().__init__(
            ErrorCode.POLICY_VIOLATION,
            f"Outbound bi chan boi DATA_EGRESS_POLICY={policy}: {url}",
        )
        self.url = url
        self.policy = policy
