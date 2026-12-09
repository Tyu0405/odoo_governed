"""Lop transport Odoo tach biet.

- Json2Transport: Odoo 19 JSON-2 API (`POST /json/2/<model>/<method>`,
  header `Authorization: bearer <key>`, `X-Odoo-Database: <db>`).
- LegacyTransport: placeholder cho Odoo 17/18 (XML-RPC/JSON-RPC) - Phase sau.

Contract JSON-2 (da kiem chung voi tai lieu Odoo 19):
- Body la JSON phang: `{"ids": [...], "context": {...}, <ten_tham_so>: gia_tri}`.
- Thanh cong: HTTP 200 + JSON return value.
- Loi: HTTP 4xx/5xx + JSON `{"name", "message", "arguments", "context", "debug"}`.
- Moi call la 1 transaction doc lap (commit khi 200, rollback khi loi).
"""

from __future__ import annotations

import time
from typing import Any, Protocol

import httpx

from odoo_governed.errors import ErrorCode, GovernedError

# Method doc idempotent - chi nhung method nay duoc retry (NFR-02).
IDEMPOTENT_METHODS: frozenset[str] = frozenset(
    {
        "search",
        "search_read",
        "search_count",
        "read",
        "name_search",
        "fields_get",
        "context_get",
        "get_views",
        "check_access",
    }
)

_RETRY_BACKOFF_S = (0.3, 0.8)


class OdooTransport(Protocol):
    """Giao tiep thap nhat toi Odoo; moi adapter phien ban implement protocol nay."""

    def call(
        self,
        model: str,
        method: str,
        *,
        ids: list[int] | None = None,
        kwargs: dict[str, Any] | None = None,
        context: dict[str, Any] | None = None,
    ) -> Any:
        """Goi 1 method tren 1 model, tra ve ket qua JSON.

        `ids`: record ids cho recordset method (vd read, message_post).
        `kwargs`: tham so theo ten cua method (JSON-2 map flat vao body).
        """
        ...

    def db_name(self) -> str:
        """Ten database Odoo dang ket noi (cho env handshake)."""
        ...


class Json2Transport:
    """Client Odoo 19 JSON-2 API (httpx, timeout 15s theo NFR-02).

    Retry co kiem soat: CHI cho method doc idempotent, toi da `retries` lan,
    backoff ngan. Khong bao gio retry create/write/unlink (tranh ban ghi dup).
    """

    def __init__(
        self,
        base_url: str,
        db: str,
        api_key: str,
        *,
        timeout: float = 15.0,
        retries: int = 2,
        http_client: httpx.Client | None = None,
        fallback_base_url: str = "",
        fallback_http_client: httpx.Client | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._db = db
        self._retries = max(0, retries)
        self._timeout = timeout
        self._api_key = api_key
        self._client = http_client or self._make_client(self._base_url)
        # Kenh du phong (vd SSH tunnel 127.0.0.1:8069 khi HTTPS public chet):
        # chi tao lazy khi request dau tien tren kenh chinh loi TransportError.
        self._fallback_url = fallback_base_url.rstrip("/") if fallback_base_url else ""
        self._fallback_client = fallback_http_client

    def _make_client(self, base_url: str) -> httpx.Client:
        return httpx.Client(
            base_url=base_url,
            timeout=self._timeout,
            headers={
                "Authorization": f"bearer {self._api_key}",
                "X-Odoo-Database": self._db,
                "Content-Type": "application/json",
                "User-Agent": "odoo-governed-mcp/0.1",
            },
        )

    def _clients(self) -> list[httpx.Client]:
        if not self._fallback_url:
            return [self._client]
        if self._fallback_client is None:
            self._fallback_client = self._make_client(self._fallback_url)
        return [self._client, self._fallback_client]

    def db_name(self) -> str:
        return self._db

    def call(
        self,
        model: str,
        method: str,
        *,
        ids: list[int] | None = None,
        kwargs: dict[str, Any] | None = None,
        context: dict[str, Any] | None = None,
    ) -> Any:
        body: dict[str, Any] = dict(kwargs or {})
        if ids is not None:
            body["ids"] = ids
        if context:
            body["context"] = context

        attempts = 1 + (self._retries if method in IDEMPOTENT_METHODS else 0)
        last_exc: GovernedError | None = None
        path = f"/json/2/{model}/{method}"
        for attempt in range(attempts):
            # Moi attempt: thu kenh chinh truoc, roi kenh du phong (neu co) -
            # fallback chi duoc dung khi kenh chinh loi ket noi, khong phai
            # khi Odoo tra loi (4xx/5xx da day du y nghia).
            for client in self._clients():
                try:
                    resp = client.post(path, json=body)
                except httpx.TransportError as exc:
                    last_exc = GovernedError(
                        ErrorCode.ODOO_UNAVAILABLE,
                        f"Khong ket noi duoc Odoo ({type(exc).__name__})",
                        detail={"model": model, "method": method},
                    )
                    continue
                if resp.status_code < 500 or attempt == attempts - 1:
                    return self._handle_response(resp, model, method)
                last_exc = GovernedError(
                    ErrorCode.ODOO_UNAVAILABLE,
                    f"Odoo tra HTTP {resp.status_code}",
                    detail={"model": model, "method": method},
                )
                break  # 5xx: sang attempt tiep theo, khong thu kenh du phong
            if attempt < attempts - 1:
                time.sleep(_RETRY_BACKOFF_S[min(attempt, len(_RETRY_BACKOFF_S) - 1)])
        raise last_exc or GovernedError(ErrorCode.ODOO_UNAVAILABLE, "Odoo khong phan hoi")

    @staticmethod
    def _handle_response(resp: httpx.Response, model: str, method: str) -> Any:
        if resp.status_code == 200:
            try:
                return resp.json()
            except ValueError as exc:
                raise GovernedError(
                    ErrorCode.ODOO_UNAVAILABLE,
                    "Odoo tra response khong phai JSON",
                    detail={"model": model, "method": method},
                ) from exc

        name, message = "", ""
        try:
            err = resp.json()
            if isinstance(err, dict):
                name = str(err.get("name") or "")
                message = str(err.get("message") or "")
        except ValueError:
            pass
        message = message or resp.text[:300]
        detail = {"model": model, "method": method, "odoo_error": name}

        if resp.status_code == 401:
            raise GovernedError(ErrorCode.AUTH_DENIED, "Odoo tu choi API key cua service user", detail=detail)
        if resp.status_code == 403:
            raise GovernedError(
                ErrorCode.POLICY_VIOLATION,
                f"Odoo tu choi quyen truy cap: {message}",
                detail=detail,
            )
        if resp.status_code == 404:
            raise GovernedError(
                ErrorCode.ODOO_UNAVAILABLE,
                f"Odoo khong tim thay {model}/{method}: {message}",
                detail=detail,
            )
        if resp.status_code == 422 or (name and "ValidationError" in name):
            raise GovernedError(
                ErrorCode.VALIDATION_ERROR, f"Odoo validation error: {message}", detail=detail
            )
        if resp.status_code >= 500:
            raise GovernedError(
                ErrorCode.ODOO_UNAVAILABLE, f"Odoo HTTP {resp.status_code}: {message}", detail=detail
            )
        raise GovernedError(
            ErrorCode.POLICY_VIOLATION,
            f"Odoo HTTP {resp.status_code} ({name}): {message}",
            detail=detail,
        )


class LegacyTransport:
    """Placeholder cho Odoo 17/18 (XML-RPC) - mo rong o phase sau."""

    def __init__(self, *_args: Any, **_kwargs: Any) -> None:
        raise NotImplementedError("Odoo 17/18 XML-RPC transport chua trien khai (phase sau)")
