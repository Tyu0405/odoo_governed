"""Chia chunk tai lieu co giu cau truc muc/trang (FR-RAG-01)."""

from __future__ import annotations

import re
from dataclasses import dataclass

_HEADING_RE = re.compile(r"^(#{1,6}\s+.+|[A-Z][^\n]{0,120}:)$")


@dataclass(frozen=True)
class Chunk:
    """Mot chunk van ban kem vi tri trong tai lieu."""

    chunk_index: int
    content: str
    section_title: str | None = None
    page_number: int | None = None


def chunk_document(
    text: str,
    *,
    max_chars: int = 1200,
    overlap: int = 120,
) -> list[Chunk]:
    """Chia text thanh chunks theo doan, giu section_title tu heading markdown.

    Phase 0: chia don gian theo doan + heading; ho tro page_number khi
    co marker `[page N]` trong text.
    """
    chunks: list[Chunk] = []
    section: str | None = None
    page: int | None = None
    buf: list[str] = []
    size = 0

    def flush() -> None:
        nonlocal buf, size
        if not buf:
            return
        content = "\n\n".join(buf).strip()
        buf, size = [], 0
        if content:
            chunks.append(Chunk(len(chunks), content[:max_chars], section_title=section, page_number=page))

    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if not para:
            continue
        m = re.match(r"\[page\s+(\d+)\]", para)
        if m:
            page = int(m.group(1))
            continue
        first_line = para.splitlines()[0].strip()
        if first_line.startswith("#"):
            section = first_line.lstrip("#").strip()[:200]
            para = "\n".join(para.splitlines()[1:]).strip()
            if not para:
                continue
        if size + len(para) > max_chars and buf:
            flush()
        buf.append(para)
        size += len(para)
        _ = overlap  # overlap don gian: giu trong cau truc cho Phase sau
    flush()
    return chunks
