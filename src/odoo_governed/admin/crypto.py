"""Ma hoa write-only cho secret admin luu DB (AES-256-GCM).

- Khoa ma hoa 32-byte derive tu `ADMIN_MASTER_KEY` (chuoi bat ky khong rong)
  bang HKDF-SHA256, salt/info co dinh theo muc dich.
- Token luu DB: `gcm1.<base64url(nonce || ciphertext||tag)>` - KHONG bao
  gio plaintext. Thieu/sai ADMIN_MASTER_KEY -> fail-closed (GovernedError).
"""

from __future__ import annotations

import base64
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from odoo_governed.errors import ErrorCode, GovernedError

_TOKEN_PREFIX = "gcm1."  # noqa: S105 - tien to dinh dang, khong phai secret
_NONCE_LEN = 12

_HKDF_SALT = b"odoo-governed"
_HKDF_INFO = b"admin-egress-config"


def _derive_key(master_key: str) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_HKDF_SALT,
        info=_HKDF_INFO,
    ).derive(master_key.encode("utf-8"))


def encrypt_secret(master_key: str, plaintext: str) -> str:
    """Ma hoa plaintext -> token `gcm1.<b64>` de luu DB."""
    if not master_key:
        raise GovernedError(
            ErrorCode.VALIDATION_ERROR,
            "ADMIN_MASTER_KEY chua cau hinh - tu choi luu secret (fail-closed)",
        )
    nonce = os.urandom(_NONCE_LEN)
    ct = AESGCM(_derive_key(master_key)).encrypt(nonce, plaintext.encode("utf-8"), None)
    return _TOKEN_PREFIX + base64.urlsafe_b64encode(nonce + ct).decode("ascii")


def decrypt_secret(master_key: str, token: str) -> str:
    """Giai ma token `gcm1.<b64>`; sai khoa/dinh dang -> fail-closed."""
    if not master_key:
        raise GovernedError(
            ErrorCode.VALIDATION_ERROR,
            "ADMIN_MASTER_KEY chua cau hinh - khong giai ma duoc secret (fail-closed)",
        )
    if not token.startswith(_TOKEN_PREFIX):
        raise GovernedError(ErrorCode.VALIDATION_ERROR, "secret luu DB sai dinh dang")
    try:
        raw = base64.urlsafe_b64decode(token[len(_TOKEN_PREFIX) :])
        return (
            AESGCM(_derive_key(master_key)).decrypt(raw[:_NONCE_LEN], raw[_NONCE_LEN:], None).decode("utf-8")
        )
    except (ValueError, InvalidTag) as exc:
        raise GovernedError(
            ErrorCode.VALIDATION_ERROR,
            "Khong giai ma duoc secret - ADMIN_MASTER_KEY khong khop",
        ) from exc


def mask_secret(plaintext: str) -> str:
    """Chuoi che read-only, vd `sk-or-...7f9a` (khong bao gio tra plaintext)."""
    if len(plaintext) < 8:
        return "***masked***"
    head = plaintext[:6] if plaintext.startswith("sk-") else plaintext[:4]
    return f"{head}...{plaintext[-4:]}"
