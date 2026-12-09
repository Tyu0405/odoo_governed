"""Export `audit_logs` ra JSONL(+gzip) kem manifest cho luu tru lanh.

- Doc stream bang server-side cursor trong transaction READ ONLY - chay duoc
  bang tai khoan chi-SELECT (vd role `mcp_audit_ro` tu migration 0002).
- Ghi file tam roi hard-link sang ten cuoi: atomic + khong bao gio ghi de.
- `manifest.json`: env, khoang nua mo [from, to) UTC, so dong, first/last,
  sha256 + bytes + rows tung file, schema_version, exported_at, tool version.
- Export KHONG sua/xoa dong nao trong `audit_logs` (bang append-only).
  TODO(HOANGDN-227): job dinh ky xoa du lieu hot > 365 ngay sau khi export +
  verify thanh cong - chua trien khai.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO, Protocol

from odoo_governed import __version__
from odoo_governed.errors import ErrorCode, GovernedError

EXPORT_SCHEMA_VERSION = 1
MANIFEST_NAME = "manifest.json"
BATCH_SIZE = 1000
EXPORT_FORMATS = ("jsonl", "jsonl.gz")

# Whitelist cot duoc xuat: `sanitized_args` da qua redactor. Khong xuat cot nao
# ngoai danh sach nay de lo neu ve sau them cot chua secret.
EXPORT_COLUMNS: tuple[str, ...] = (
    "audit_id",
    "trace_id",
    "timestamp_utc",
    "env",
    "caller_id",
    "caller_role",
    "tool_name",
    "tool_tier",
    "input_sha256",
    "sanitized_args",
    "policy_decision",
    "deny_reason",
    "odoo_model",
    "odoo_record_id",
    "citations_used",
    "egress_provider",
    "latency_ms",
    "status",
    "error_code",
)


def parse_iso_utc(raw: str) -> datetime:
    """Parse ISO 8601; naive duoc hieu la UTC. Tra ve aware UTC."""
    try:
        dt = datetime.fromisoformat(raw.strip())
    except ValueError as exc:
        raise GovernedError(ErrorCode.VALIDATION_ERROR, f"khong phai ISO 8601: {raw!r}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def iso_z(dt: datetime) -> str:
    """ISO 8601 UTC voi hau to Z."""
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _tag(dt: datetime) -> str:
    """Tag filename-safe: 20270101T000000Z (dau ':' khong hop le tren NTFS)."""
    return dt.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return iso_z(value)
    if value is None or isinstance(value, (str, int, float, bool, dict, list)):
        return value
    return str(value)


def iter_audit_rows(
    conninfo: str,
    env: str,
    ts_from: datetime,
    ts_to: datetime,
    *,
    batch_size: int = BATCH_SIZE,
) -> Iterator[dict[str, Any]]:
    """Stream rows theo lo (server-side cursor), transaction READ ONLY.

    Thu tu on dinh (timestamp_utc, audit_id); khoang nua mo [from, to).
    """
    import psycopg
    from psycopg.rows import dict_row

    cols = ", ".join(EXPORT_COLUMNS)
    with psycopg.connect(conninfo) as conn:
        conn.read_only = True
        with conn.cursor(name="odoo_gov_audit_export", row_factory=dict_row) as cur:
            cur.itersize = batch_size
            cur.execute(
                f"SELECT {cols} FROM audit_logs "  # noqa: S608 - EXPORT_COLUMNS la hang cung
                "WHERE env = %s AND timestamp_utc >= %s AND timestamp_utc < %s "
                "ORDER BY timestamp_utc, audit_id",
                (env, ts_from, ts_to),
            )
            for row in cur:
                yield {k: _jsonable(v) for k, v in row.items()}


class _Hasher(Protocol):
    """Giao dien toi thieu cua hash object (hashlib.sha256()...)."""

    def update(self, data: bytes) -> None: ...


class _HashingWriter:
    """Boc BinaryIO: cap nhat sha256 tren moi byte ghi ra dia."""

    def __init__(self, raw: BinaryIO, hasher: _Hasher) -> None:
        self._raw = raw
        self._hasher = hasher

    def write(self, data: bytes) -> int:
        self._hasher.update(data)
        return self._raw.write(data)

    def flush(self) -> None:
        self._raw.flush()


@dataclass(frozen=True)
class ExportResult:
    manifest_path: Path
    data_path: Path
    manifest: dict[str, Any]


def _publish(tmp: Path, dst: Path) -> None:
    """Hard-link tmp -> dst: atomic va fail neu dst da ton tai (khong ghi de)."""
    try:
        os.link(tmp, dst)
    except FileExistsError as exc:
        raise GovernedError(ErrorCode.VALIDATION_ERROR, f"file da ton tai, khong ghi de: {dst}") from exc
    finally:
        tmp.unlink(missing_ok=True)


def export_rows(
    rows: Iterable[dict[str, Any]],
    out_dir: Path,
    *,
    env: str,
    ts_from: datetime,
    ts_to: datetime,
    fmt: str = "jsonl.gz",
    exported_at: datetime | None = None,
) -> ExportResult:
    """Ghi rows ra data file + manifest.json trong out_dir.

    Data file hoan tat truoc; manifest publish cuoi cung la dau hieu export
    thanh cong. Neu manifest da ton tai thi data file vua tao bi don sach.
    """
    if fmt not in EXPORT_FORMATS:
        raise GovernedError(ErrorCode.VALIDATION_ERROR, f"format khong ho tro: {fmt}")
    out_dir.mkdir(parents=True, exist_ok=True)
    data_name = f"audit_logs_{env}_{_tag(ts_from)}_{_tag(ts_to)}.{fmt}"
    data_path = out_dir / data_name
    manifest_path = out_dir / MANIFEST_NAME
    tmp_data = out_dir / f".{data_name}.tmp"
    tmp_manifest = out_dir / f".{MANIFEST_NAME}.tmp"

    hasher = hashlib.sha256()
    count = 0
    first: dict[str, Any] | None = None
    last: dict[str, Any] | None = None
    with open(tmp_data, "wb") as raw:
        hashed = _HashingWriter(raw, hasher)
        # mtime=0: gzip deterministic - cung input ra cung sha256.
        gz = gzip.GzipFile(fileobj=hashed, mode="wb", mtime=0) if fmt == "jsonl.gz" else None
        sink: Any = gz if gz is not None else hashed
        for row in rows:
            sink.write(json.dumps(row, ensure_ascii=False, sort_keys=True).encode("utf-8") + b"\n")
            last = {"audit_id": row.get("audit_id"), "timestamp_utc": row.get("timestamp_utc")}
            if first is None:
                first = last
            count += 1
        if gz is not None:
            gz.close()
    size = tmp_data.stat().st_size

    manifest: dict[str, Any] = {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "tool": {"name": "odoo-gov", "version": __version__},
        "env": env,
        "from": iso_z(ts_from),
        "to": iso_z(ts_to),
        "exported_at": iso_z(exported_at or datetime.now(UTC)),
        "row_count": count,
        "first": first,
        "last": last,
        "files": [
            {
                "path": data_name,
                "format": fmt,
                "rows": count,
                "bytes": size,
                "sha256": hasher.hexdigest(),
            }
        ],
    }
    tmp_manifest.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    _publish(tmp_data, data_path)
    try:
        _publish(tmp_manifest, manifest_path)
    except BaseException:
        data_path.unlink(missing_ok=True)
        raise
    return ExportResult(manifest_path=manifest_path, data_path=data_path, manifest=manifest)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _count_lines(path: Path) -> int:
    with open(path, "rb") as f:
        magic = f.read(2)
    if magic == b"\x1f\x8b":
        with gzip.open(path, "rb") as f:
            return sum(1 for _ in f)
    with open(path, "rb") as f:
        return sum(1 for _ in f)


def verify_manifest(manifest_path: Path) -> list[str]:
    """Tinh lai sha256 + so dong tung file trong manifest. [] = hop le."""
    try:
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"manifest khong doc duoc: {exc}"]
    base = manifest_path.parent
    problems: list[str] = []
    total = 0
    for entry in manifest.get("files") or []:
        rel = str(entry.get("path", ""))
        if Path(rel).name != rel:
            problems.append(f"path khong hop le: {rel!r}")
            continue
        fp = base / rel
        if not fp.is_file():
            problems.append(f"thieu file: {rel}")
            continue
        if _sha256_file(fp) != entry.get("sha256"):
            problems.append(f"sha256 lech: {rel}")
        rows_found = _count_lines(fp)
        if rows_found != entry.get("rows"):
            problems.append(f"so dong lech: {rel} (manifest={entry.get('rows')}, thuc te={rows_found})")
        total += rows_found
    if manifest.get("row_count") != total:
        problems.append(f"row_count lech: manifest={manifest.get('row_count')}, thuc te={total}")
    return problems
