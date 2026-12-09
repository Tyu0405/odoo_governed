"""answer(question, user) - interface cho eval runner (P4-3).

Dung lai AgentService; moi cau hoi chay tren thread rieng `eval-<sha>` de
khong dinh checkpoint cua hoi thoai khac. Neu agent de xuat lenh ghi, answer
tra ve ban xem truoc dang text - TUYET DOI khong tu xac nhan (eval khong co
quyen ghi; HITL luon do nguoi dung quyet).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from odoo_governed.agent.service import AgentService
from odoo_governed.agent.sessions import ResolvedChatSession
from odoo_governed.auth.keys import hash_api_key
from odoo_governed.errors import ErrorCode, GovernedError


@dataclass(frozen=True)
class AnswerUser:
    """'user' phia eval runner: scoped key plaintext cua user can mo phong.

    key_id + caller_id duoc tra tu KeyStore bang hash - khong tin caller_id
    tu runner (isolation phai khop scoped key that).
    """

    scoped_key: str
    caller_id: str = "eval-runner"


def _eval_session(scoped_key: str, key_record: Any, caller_id: str) -> ResolvedChatSession:
    return ResolvedChatSession(
        scoped_key=scoped_key,
        scoped_key_id=key_record.key_id,
        caller_id=caller_id or key_record.caller_id,
        csrf="",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )


def answer(
    question: str,
    user: AnswerUser | str,
    *,
    service: AgentService,
    key_store: Any,
) -> str:
    """Tra loi 1 cau hoi nhu `user` - entry point cho P4-3 eval runner.

    - `user` la AnswerUser (hoac scoped key plaintext - shorthand).
    - Thread `eval-<sha(question,key)>`: moi cau hoi doc lap, van giu checkpoint.
    - Ket qua confirm (pending) duoc render thanh text preview - khong bao gio
      tu approve.
    """
    scoped_key = user.scoped_key if isinstance(user, AnswerUser) else str(user)
    caller = user.caller_id if isinstance(user, AnswerUser) else "eval-runner"
    record = key_store.lookup(hash_api_key(scoped_key))
    if record is None or not record.is_active:
        raise GovernedError(ErrorCode.AUTH_DENIED, "Scoped key khong hop le hoac da revoke")
    session = _eval_session(scoped_key, record, caller)
    slug = "eval-" + hashlib.sha256(f"{record.key_id}|{question}".encode()).hexdigest()[:12]
    result = service.chat(session, question, thread_slug=slug)
    if result.kind == "confirm":
        pending = result.pending or {}
        import json

        return (
            "LENH GHI DANG CHO XAC NHAN (eval khong tu xac nhan - khong ghi):\n"
            f"tool={pending.get('tool')} args="
            f"{json.dumps(pending.get('args'), ensure_ascii=False, default=str)}\n"
            f"preview={json.dumps(pending.get('preview'), ensure_ascii=False, default=str)}"
        )
    return result.text
