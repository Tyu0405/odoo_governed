"""Nap tai lieu vao rag_documents/rag_chunks (FR-RAG-01) + reindex.

Uu tien metadata: sidecar `<file>.meta.json` > marker inline trong file
(`visibility=restricted`, `allowed_roles=[...]`, `doc_type=...`) > tham so CLI
> suy luan theo thu muc/extension. Idempotent theo (env, content_sha256,
version); file cung source_uri doi noi dung -> update tai cho.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from odoo_governed.errors import ErrorCode, GovernedError
from odoo_governed.rag.chunking import chunk_document
from odoo_governed.rag.embeddings import EmbeddingProvider
from odoo_governed.rag.store import (
    DOC_TYPES,
    VISIBILITIES,
    ChunkInsert,
    RagDocMeta,
    RagStore,
)

INGEST_EXTS: frozenset[str] = frozenset({".md", ".markdown", ".txt", ".json"})

# Marker ACL chi duoc doc trong header (N dong dau) hoac sidecar .meta.json -
# khong regex toan than tai lieu (noi dung co the gia mao marker, vi du
# email prompt-injection).
_MARKER_SCAN_LINES = 15
_MARKER_VIS = re.compile(r"visibility\s*=\s*(public|restricted)", re.IGNORECASE)
_MARKER_ROLES = re.compile(r"allowed_roles\s*=\s*\[([^\]]*)\]", re.IGNORECASE)
_MARKER_DTYPE = re.compile(r"doc_type\s*=\s*['\"]?(\w+)", re.IGNORECASE)
_MARKER_VERSION = re.compile(r"doc_version\s*=\s*['\"]?([\w.\-]+)", re.IGNORECASE)
_HEADING = re.compile(r"^#{1,6}\s+(.+)$", re.MULTILINE)

# doc_type mac dinh theo ten thu muc chua file
_DIR_DOC_TYPES = {"sop_docs": "sop", "documents": "invoice_archive"}

# doc_type khac 'sop' khong khai bao quyen -> fail-closed restricted cho
# role nay (invoice_archive chua du lieu tai chinh nhay cam).
_DEFAULT_RESTRICTED_ROLES: tuple[str, ...] = ("finance", "admin")


@dataclass(frozen=True)
class IngestDefaults:
    """Mac dinh khi file khong khai bao metadata."""

    doc_type: str | None = None
    visibility: str | None = None
    allowed_roles: tuple[str, ...] | None = None
    version: str = "1.0"


@dataclass
class IngestReport:
    """Ket qua mot lan `rag ingest`."""

    env: str
    embedding_model: str
    embedding_dim: int
    scanned_files: int = 0
    inserted: int = 0
    updated: int = 0
    skipped: int = 0
    chunks_written: int = 0
    warnings: list[str] = field(default_factory=list)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _infer_doc_type(path: Path) -> str:
    return _DIR_DOC_TYPES.get(path.parent.name, "sop")


def _title_from(text: str, path: Path) -> str:
    m = _HEADING.search(text)
    return m.group(1).strip()[:500] if m else path.stem


def load_doc_meta(
    path: Path,
    text: str,
    *,
    defaults: IngestDefaults | None = None,
) -> RagDocMeta:
    """Giai metadata cho 1 file: sidecar > marker inline > defaults > suy luan."""
    d = defaults or IngestDefaults()

    sidecar: dict[str, Any] = {}
    side_path = path.with_name(path.name + ".meta.json")
    if side_path.exists():
        sidecar = json.loads(side_path.read_text(encoding="utf-8"))

    # Marker chi hop le trong vung header (dong dau file) hoac sidecar.
    header = "\n".join(text.splitlines()[:_MARKER_SCAN_LINES])
    vis_m = _MARKER_VIS.search(header)
    roles_m = _MARKER_ROLES.search(header)
    dtype_m = _MARKER_DTYPE.search(header)
    ver_m = _MARKER_VERSION.search(header)

    doc_type = (
        sidecar.get("doc_type")
        or (dtype_m.group(1) if dtype_m else None)
        or d.doc_type
        or _infer_doc_type(path)
    ).lower()
    if doc_type not in DOC_TYPES:
        raise GovernedError(
            ErrorCode.VALIDATION_ERROR,
            f"{path.name}: doc_type '{doc_type}' khong hop le (co: {', '.join(sorted(DOC_TYPES))})",
        )

    explicit_vis = sidecar.get("visibility") or (vis_m.group(1) if vis_m else None) or d.visibility
    if explicit_vis is not None:
        visibility = explicit_vis.lower()
    else:
        # Fail-closed: chi 'sop' duoc mac dinh public; doc_type khac
        # (invoice_archive, contract, catalog, policy) -> restricted.
        visibility = "public" if doc_type == "sop" else "restricted"
    if visibility not in VISIBILITIES:
        raise GovernedError(
            ErrorCode.VALIDATION_ERROR,
            f"{path.name}: visibility '{visibility}' khong hop le (public|restricted)",
        )

    roles: list[str] | None = None
    if "allowed_roles" in sidecar:
        roles = [str(r).strip() for r in sidecar["allowed_roles"] if str(r).strip()]
    elif roles_m:
        roles = [r.strip().strip("'\"") for r in roles_m.group(1).split(",") if r.strip()]
    elif d.allowed_roles is not None:
        roles = list(d.allowed_roles)
    elif visibility == "restricted" and explicit_vis is None:
        # Fail-closed mac dinh: tai lieu nhay cam khong khai bao quyen ->
        # chi finance/admin doc duoc (public chi khi khai bao tuong minh).
        roles = list(_DEFAULT_RESTRICTED_ROLES)

    return RagDocMeta(
        title=str(sidecar.get("title") or _title_from(text, path)),
        doc_type=doc_type,
        visibility=visibility,
        allowed_roles=tuple(roles or ()),
        version=str(sidecar.get("version") or (ver_m.group(1) if ver_m else None) or d.version),
        source_uri=sidecar.get("source_uri") or str(path),
        content_sha256=_sha256(text),
        effective_date=sidecar.get("effective_date"),
    )


def _build_chunks(
    embedder: EmbeddingProvider,
    *,
    text: str,
    metadata: dict[str, Any],
) -> list[ChunkInsert]:
    chunks = chunk_document(text)
    vectors = embedder.embed([c.content for c in chunks])
    return [
        ChunkInsert(
            chunk_index=c.chunk_index,
            content=c.content,
            embedding=vec,
            section_title=c.section_title,
            page_number=c.page_number,
            metadata=metadata,
        )
        for c, vec in zip(chunks, vectors, strict=True)
    ]


def ingest_directory(
    store: RagStore,
    embedder: EmbeddingProvider,
    root: Path,
    *,
    env: str,
    defaults: IngestDefaults | None = None,
    scanner: Any = None,
) -> IngestReport:
    """Nap de quy 1 file/thu muc vao RAG store. Idempotent theo content hash."""
    report = IngestReport(env=env, embedding_model=embedder.model_name, embedding_dim=embedder.dim)
    if embedder.dim <= 0:
        raise GovernedError(ErrorCode.VALIDATION_ERROR, "embedding_dim phai > 0")

    if root.is_file():
        files = [root]
    elif root.is_dir():
        files = sorted(
            p
            for p in root.rglob("*")
            if p.is_file() and p.suffix.lower() in INGEST_EXTS and not p.name.endswith(".meta.json")
        )
    else:
        raise GovernedError(ErrorCode.VALIDATION_ERROR, f"Khong tim thay: {root}")

    for path in files:
        report.scanned_files += 1
        text = path.read_text(encoding="utf-8", errors="replace")
        meta = load_doc_meta(path, text, defaults=defaults)

        if scanner is not None and scanner.is_suspect(text):
            report.warnings.append(f"INJECTION_SUSPECTED: {path.name}")

        # Idempotent: cung (env, sha256, version) -> bo qua
        if store.find_document(env, meta.content_sha256, meta.version) is not None:
            report.skipped += 1
            continue

        meta_md = {"source_uri": meta.source_uri, "file": path.name}
        by_source = store.find_document_by_source(env, meta.source_uri)
        # Atomic: doc meta + sha + toan bo chunks trong 1 transaction - loi
        # giua chung rollback het, khong de doc "sha moi 0 chunks" bi skip.
        chunks = _build_chunks(embedder, text=text, metadata=meta_md)
        store.save_document(
            env,
            meta,
            embedding_model=embedder.model_name,
            embedding_dim=embedder.dim,
            chunks=chunks,
            existing_doc_id=by_source.doc_id if by_source is not None else None,
        )
        report.chunks_written += len(chunks)
        if by_source is not None:
            report.updated += 1
        else:
            report.inserted += 1
    return report


def reindex_documents(store: RagStore, embedder: EmbeddingProvider, env: str) -> dict[str, Any]:
    """Re-embed cac doc co embedding_model/dim khac provider hien tai.

    Reindex re-embed lai `content` da luu trong rag_chunks - khong can file
    goc. Dung khi doi EMBEDDING_MODEL.
    """
    stale = [
        d
        for d in store.list_documents(env)
        if d.is_active and (d.embedding_model != embedder.model_name or d.embedding_dim != embedder.dim)
    ]
    total = 0
    for d in stale:
        rows = store.list_chunks(d.doc_id)
        vectors = embedder.embed([r.content for r in rows])
        for row, vec in zip(rows, vectors, strict=True):
            store.update_chunk_embedding(row.chunk_id, vec)
            total += 1
        store.update_embedding_meta(d.doc_id, embedder.model_name, embedder.dim)
    return {
        "env": env,
        "docs_reindexed": len(stale),
        "chunks_reindexed": total,
        "embedding_model": embedder.model_name,
        "embedding_dim": embedder.dim,
    }
