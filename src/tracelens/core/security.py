"""API-key generation and hashing, and constant-time token comparison.

Keys look like ``tl_<43 url-safe chars>`` (32 random bytes). Only the SHA-256 of
the full key is stored; the first ``PREFIX_LENGTH`` characters are kept in clear
so operators can tell keys apart in listings. Plain SHA-256 is adequate here
because the key is a high-entropy random secret, not a password: there is
nothing to crack by brute force, and a salted slow hash would only make every
ingest request slower.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass

KEY_PREFIX = "tl_"
PREFIX_LENGTH = len(KEY_PREFIX) + 8
KEY_LENGTH = len(KEY_PREFIX) + 43  # token_urlsafe(32) is 43 characters


@dataclass(frozen=True)
class GeneratedKey:
    plaintext: str
    prefix: str
    key_hash: str


def hash_api_key(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def generate_api_key() -> GeneratedKey:
    plaintext = KEY_PREFIX + secrets.token_urlsafe(32)
    return GeneratedKey(
        plaintext=plaintext, prefix=plaintext[:PREFIX_LENGTH], key_hash=hash_api_key(plaintext)
    )


def looks_like_api_key(value: str) -> bool:
    """Cheap shape check so garbage never reaches the database."""
    return value.startswith(KEY_PREFIX) and len(value) == KEY_LENGTH and value.isascii()


def tokens_match(expected: str, presented: str) -> bool:
    """Constant-time comparison; never leaks how many leading characters matched."""
    return hmac.compare_digest(expected.encode("utf-8"), presented.encode("utf-8"))
