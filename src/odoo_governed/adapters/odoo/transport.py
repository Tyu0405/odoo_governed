"""Lop transport Odoo tach biet.

- Json2Transport: Odoo 19 JSON-2 API (`POST /json/2/<model>/<method>`,
  header `Authorization: bearer <key>`, `X-Odoo-Database: <db>`).
- LegacyTransport: placeholder cho Odoo 17/18 (XML-RPC/JSON-RPC) - Phase sau.
"""

from __future__ import annotations

from typing import Any, Protocol

import httpx


class OdooTransport(Protocol):
    """Giao tiep thap nhat toi Odoo; moi adapter phien ban implement protocol nay."""

    def call(
        self,
        model: str,
        method: str,
        *,
        args: list[Any] | None = None,
        kwargs: dict[str, Any] | None = None,
    ) -> Any:
        """Goi 1 method tren 1 model, tra ve ket qua JSON."""
        ...

    def db_name(self) -> str:
        """Ten database Odoo dang ket noi (cho env handshake)."""
        ...


class Json2Transport:
    """Client Odoo 19 JSON-2 API (httpx, timeout 15s theo NFR-02)."""

    def __init__(
        self,
        base_url: str,
        db: str,
        api_key: str,
        *,
        timeout: float = 15.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._db = db
        self._client = http_client or httpx.Client(
            base_url=self._base_url,
            timeout=timeout,
            headers={
                "Authorization": f"bearer {api_key}",
                "X-Odoo-Database": db,
                "Content-Type": "application/json",
            },
        )

    def db_name(self) -> str:
        return self._db

    def call(
        self,
        model: str,
        method: str,
        *,
        args: list[Any] | None = None,
        kwargs: dict[str, Any] | None = None,
    ) -> Any:
        resp = self._client.post(
            f"/json/2/{model}/{method}",
            json={"args": args or [], "kwargs": kwargs or {}},
        )
        resp.raise_for_status()
        return resp.json()


class LegacyTransport:
    """Placeholder cho Odoo 17/18 (XML-RPC) - mo rong o phase sau."""

    def __init__(self, *_args: Any, **_kwargs: Any) -> None:
        raise NotImplementedError("Odoo 17/18 XML-RPC transport chua trien khai (phase sau)")
