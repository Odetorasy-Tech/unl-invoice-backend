"""Encrypts saved logins (SAP password, ...) with a key derived from AUTH_SECRET."""
import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings


def _fernet(purpose: str) -> Fernet:
    key = hashlib.sha256(f"uniterm-{purpose}:".encode() + settings.AUTH_SECRET.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt(value: str, purpose: str) -> str:
    return _fernet(purpose).encrypt(value.encode()).decode()


def decrypt(value: str, purpose: str) -> str:
    try:
        return _fernet(purpose).decrypt(value.encode()).decode()
    except InvalidToken:
        raise RuntimeError("Saved login can't be read (AUTH_SECRET changed?). Connect again.")
