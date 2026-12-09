"""Single-use tokens (app spec §3, §9).

A token is 128 random bits, URL-safe. Only its SHA-256 hash is stored; the
plain token exists only in the link handed out (member, sign-in, session
cookie or report link). Look a token up by hashing what was presented.
"""

from __future__ import annotations

import hashlib
import secrets

TOKEN_BYTES = 16  # 128 bits
HASH_HEX_LEN = 64


def new_token() -> str:
    return secrets.token_urlsafe(TOKEN_BYTES)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()
