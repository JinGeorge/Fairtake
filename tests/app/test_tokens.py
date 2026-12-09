import base64
import hashlib
import re

from app.tokens import hash_token, new_token


def test_token_is_128_bits_and_url_safe():
    token = new_token()
    assert re.fullmatch(r"[A-Za-z0-9_-]+", token)
    assert len(base64.urlsafe_b64decode(token + "==")) == 16


def test_tokens_are_unique():
    assert len({new_token() for _ in range(1000)}) == 1000


def test_hash_is_sha256_hex_and_not_the_token():
    token = new_token()
    h = hash_token(token)
    assert h == hashlib.sha256(token.encode()).hexdigest() and len(h) == 64
    assert token not in h
