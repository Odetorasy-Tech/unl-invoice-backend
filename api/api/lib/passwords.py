"""
Password hashing.

New hashes: Argon2id (argon2-cffi), unique random salt per hash.
Old hashes from the Express app: Node crypto.scrypt, stored as
"saltHex:hashHex" (N=16384, r=8, p=1, 64-byte key, and the *hex text* of the
salt used as the salt bytes). Old hashes keep working and are upgraded to
Argon2 the next time the user logs in.
"""
import hashlib
import hmac

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_ph = PasswordHasher()  # argon2id with library defaults

_SCRYPT_N, _SCRYPT_R, _SCRYPT_P, _SCRYPT_KEYLEN = 16384, 8, 1, 64


def hash_password(plain: str) -> str:
    return _ph.hash(plain)


def is_legacy_hash(stored: str | None) -> bool:
    return bool(stored) and not stored.startswith("$argon2")


def _verify_node_scrypt(plain: str, stored: str) -> bool:
    salt, sep, hash_hex = stored.partition(":")
    if not sep or not salt or not hash_hex:
        return False
    derived = hashlib.scrypt(
        plain.encode(), salt=salt.encode(), n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=_SCRYPT_KEYLEN
    )
    return hmac.compare_digest(derived.hex(), hash_hex)


def verify_password(plain: str, stored: str | None) -> bool:
    if not stored:
        return False
    if stored.startswith("$argon2"):
        try:
            return _ph.verify(stored, plain)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False
    return _verify_node_scrypt(plain, stored)


def needs_rehash(stored: str | None) -> bool:
    if not stored:
        return False
    if is_legacy_hash(stored):
        return True
    try:
        return _ph.check_needs_rehash(stored)
    except InvalidHashError:
        return True
