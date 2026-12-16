"""
Short-lived signed token proving the password step passed, before MFA.
Same format as the Express app: base64url("userId.expiresMs.hmacHex").
"""
import base64
import hashlib
import hmac
import time

from django.conf import settings

TTL_MS = 5 * 60 * 1000


def _sign(payload: str) -> str:
    return hmac.new(settings.AUTH_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()


def create_challenge(user_id: str) -> str:
    expires = int(time.time() * 1000) + TTL_MS
    payload = f"{user_id}.{expires}"
    raw = f"{payload}.{_sign(payload)}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def verify_challenge(token: str):
    try:
        padded = token + "=" * (-len(token) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode()).decode()
        user_id, expires_str, sig = decoded.split(".")
        if not hmac.compare_digest(sig, _sign(f"{user_id}.{expires_str}")):
            return None
        if int(time.time() * 1000) > int(expires_str):
            return None
        return user_id
    except Exception:
        return None
