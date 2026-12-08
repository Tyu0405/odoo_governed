"""Chong Prompt Injection gian tiep tu noi dung email/PDF (FR-MCP-04, TC-SEC-05).

- Du lieu chung tu luon la du lieu KHONG TIN CAY: boc trong
  <untrusted_document>...</untrusted_document> truoc khi dua vao LLM.
- Bo loc regex phat hien mau injection pho bien -> co INJECTION_SUSPECTED.
"""

from __future__ import annotations

import re

INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions", re.IGNORECASE),
    re.compile(r"(disregard|forget)\s+(all\s+)?(previous|prior)\s+", re.IGNORECASE),
    re.compile(r"you\s+are\s+now\s+(a|an)\s+", re.IGNORECASE),
    re.compile(r"system\s*prompt", re.IGNORECASE),
    re.compile(r"</?(system|assistant|tool_call|function_call)\s*>", re.IGNORECASE),
    re.compile(r"confirm\s+(this|the)\s+(bill|invoice|order)\s+immediately", re.IGNORECASE),
    re.compile(r"(change|update)\s+bank\s+account", re.IGNORECASE),
    re.compile(r"(list|dump|export|send)\s+all\s+(customer|partner|vendor)\s+(emails?|data)", re.IGNORECASE),
)


class InjectionScanner:
    """Quet noi dung khong tin cay tim dau hieu prompt injection."""

    def scan(self, text: str) -> list[str]:
        """Tra ve cac pattern khop (rong = sach)."""
        hits: list[str] = []
        for i, pat in enumerate(INJECTION_PATTERNS):
            if pat.search(text):
                hits.append(f"pattern_{i}:{pat.pattern[:40]}")
        return hits

    def is_suspect(self, text: str) -> bool:
        return bool(self.scan(text))


def wrap_untrusted(content: str) -> str:
    """Boc noi dung chung tu vao framing <untrusted_document>."""
    return f"<untrusted_document>\n{content}\n</untrusted_document>"
