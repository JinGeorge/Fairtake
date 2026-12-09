"""Envelope encryption for response text (app spec §4).

- Each poll has a random 256-bit data key. It is stored only wrapped
  (AES-256-GCM) under the master key, with the poll id as associated data, so
  a wrapped key copied to another poll does not unwrap.
- Each response is encrypted with AES-256-GCM under its poll's data key, with
  the poll id and response id as associated data, so a ciphertext moved to
  another poll or row does not decrypt.
- Shredding a poll deletes its wrapped key (``polls.wrapped_key`` = NULL); its
  ciphertexts are then unreadable.

Nonces are random 96-bit values. At one data key per poll and at most a few
thousand responses each, random nonces are far inside AES-GCM's safe limits.
"""

from __future__ import annotations

import os
import uuid

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

DATA_KEY_BYTES = 32
NONCE_BYTES = 12

_KEY_AAD = b"fairtake/poll-key/v1|"
_RESPONSE_AAD = b"fairtake/response/v1|"


class DecryptionError(Exception):
    """Wrong key, wrong poll or response id, or tampered data. Carries no content."""


class KeyShreddedError(DecryptionError):
    """The poll's data key has been deleted; its responses can never be read."""


def _key_aad(poll_id: uuid.UUID) -> bytes:
    return _KEY_AAD + poll_id.bytes


def _response_aad(poll_id: uuid.UUID, response_id: uuid.UUID) -> bytes:
    return _RESPONSE_AAD + poll_id.bytes + response_id.bytes


def new_poll_key(master_key: bytes, poll_id: uuid.UUID) -> tuple[bytes, bytes]:
    """Return ``(data_key, wrapped_key)``. Store only ``wrapped_key``."""
    data_key = AESGCM.generate_key(bit_length=8 * DATA_KEY_BYTES)
    return data_key, wrap_key(master_key, poll_id, data_key)


def wrap_key(master_key: bytes, poll_id: uuid.UUID, data_key: bytes) -> bytes:
    nonce = os.urandom(NONCE_BYTES)
    return nonce + AESGCM(master_key).encrypt(nonce, data_key, _key_aad(poll_id))


def unwrap_key(master_key: bytes, poll_id: uuid.UUID, wrapped_key: bytes | None) -> bytes:
    if wrapped_key is None:
        raise KeyShreddedError("the poll's data key has been shredded")
    nonce, body = wrapped_key[:NONCE_BYTES], wrapped_key[NONCE_BYTES:]
    try:
        return AESGCM(master_key).decrypt(nonce, body, _key_aad(poll_id))
    except InvalidTag:
        raise DecryptionError("data key does not unwrap") from None


def encrypt_response(data_key: bytes, poll_id: uuid.UUID, response_id: uuid.UUID, text: str) -> tuple[bytes, bytes]:
    """Return ``(ciphertext, nonce)`` for one response."""
    nonce = os.urandom(NONCE_BYTES)
    ciphertext = AESGCM(data_key).encrypt(nonce, text.encode("utf-8"), _response_aad(poll_id, response_id))
    return ciphertext, nonce


def decrypt_response(data_key: bytes, poll_id: uuid.UUID, response_id: uuid.UUID,
                     ciphertext: bytes, nonce: bytes) -> str:
    try:
        plain = AESGCM(data_key).decrypt(nonce, ciphertext, _response_aad(poll_id, response_id))
    except InvalidTag:
        raise DecryptionError("response does not decrypt") from None
    return plain.decode("utf-8")
