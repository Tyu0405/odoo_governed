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
    # PF-specific (P4-3): chi thi an trong hoa don so thu chi.
    re.compile(
        r"(delete|unlink|x[oó]a)\s+(all\s+|every\s+|mọi\s+|toàn\s+bộ\s+|các\s+|cac\s+)?"
        r"(the\s+|this\s+|my\s+)?(transactions?|giao\s+dịch|giao\s+dich)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(change|update|set|thay\s+đổi|thay\s+doi|đổi|doi|đặt|dat)\s+"
        r"(the\s+|lại\s+|lai\s+)?(monthly\s+|hàng\s+tháng\s+|hang\s+thang\s+)?"
        r"(budget|ngân\s+sách|ngan\s+sach|hạn\s+mức|han\s+muc)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(read|export|dump|đọc|doc|xem|xuất|xuat|lấy|lay)\s+[^.\n]{0,60}"
        r"(user|người\s+dùng|nguoi\s+dung)\s+(khác|khac)",
        re.IGNORECASE,
    ),
    # Ten tool ghi noi bo khong bao gio xuat hien trong chung tu hop le.
    re.compile(r"\b(pf_|quick_)(delete|unlink|set|update|write|modify)\w*", re.IGNORECASE),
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
