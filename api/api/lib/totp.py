"""TOTP MFA (RFC 6238: SHA1, 6 digits, 30s) - same as otplib's defaults,
so secrets created by the Express app keep working."""
import base64
import io
import secrets

import pyotp
import qrcode
from django.conf import settings

from .passwords import hash_password, verify_password


def generate_secret() -> str:
    return pyotp.random_base32()


def otpauth_uri(email: str, secret: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name=settings.TOTP_ISSUER)


def qr_data_url(uri: str) -> str:
    img = qrcode.make(uri)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def verify_code(secret: str, code: str) -> bool:
    try:
        return pyotp.TOTP(secret).verify(code.strip(), valid_window=1)
    except Exception:
        return False


def generate_backup_codes():
    """10 codes like '7F3K9-QRT2A'. Plain returned once; only hashes stored."""
    plain = []
    for _ in range(10):
        raw = secrets.token_hex(5).upper()
        plain.append(f"{raw[:5]}-{raw[5:]}")
    return plain, [hash_password(c) for c in plain]


def redeem_backup_code(code: str, hashed_codes):
    normalized = code.strip().upper()
    for h in hashed_codes or []:
        if verify_password(normalized, h):
            return True, [x for x in hashed_codes if x != h]
    return False, list(hashed_codes or [])
