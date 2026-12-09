"""Envelope encryption (app spec §4, §11.1)."""

import os
import uuid

import pytest

from app import crypto
from app.crypto import DecryptionError, KeyShreddedError

TEXT = "Keep the pool open until 10pm on weekends, please."


@pytest.fixture
def ids():
    return uuid.uuid4(), uuid.uuid4()


@pytest.fixture
def master():
    return os.urandom(32)


def test_round_trip(master, ids):
    poll_id, rid = ids
    data_key, wrapped = crypto.new_poll_key(master, poll_id)
    ct, nonce = crypto.encrypt_response(data_key, poll_id, rid, TEXT)
    assert TEXT.encode() not in ct
    assert crypto.decrypt_response(crypto.unwrap_key(master, poll_id, wrapped), poll_id, rid, ct, nonce) == TEXT


def test_unicode_round_trip(master, ids):
    poll_id, rid = ids
    data_key, _ = crypto.new_poll_key(master, poll_id)
    text = "Café hours — 🏊 later please"
    assert crypto.decrypt_response(data_key, poll_id, rid, *crypto.encrypt_response(data_key, poll_id, rid, text)) == text


def test_ciphertext_moved_to_another_poll_fails(master, ids):
    poll_id, rid = ids
    data_key, _ = crypto.new_poll_key(master, poll_id)
    ct, nonce = crypto.encrypt_response(data_key, poll_id, rid, TEXT)
    # Same key (worst case), other poll id: the associated data no longer matches.
    with pytest.raises(DecryptionError):
        crypto.decrypt_response(data_key, uuid.uuid4(), rid, ct, nonce)
    # The other poll's own key fails too.
    other_poll = uuid.uuid4()
    other_key, _ = crypto.new_poll_key(master, other_poll)
    with pytest.raises(DecryptionError):
        crypto.decrypt_response(other_key, other_poll, rid, ct, nonce)


def test_ciphertext_moved_to_another_response_id_fails(master, ids):
    poll_id, rid = ids
    data_key, _ = crypto.new_poll_key(master, poll_id)
    ct, nonce = crypto.encrypt_response(data_key, poll_id, rid, TEXT)
    with pytest.raises(DecryptionError):
        crypto.decrypt_response(data_key, poll_id, uuid.uuid4(), ct, nonce)


def test_tampered_ciphertext_fails(master, ids):
    poll_id, rid = ids
    data_key, _ = crypto.new_poll_key(master, poll_id)
    ct, nonce = crypto.encrypt_response(data_key, poll_id, rid, TEXT)
    flipped = bytes([ct[0] ^ 1]) + ct[1:]
    with pytest.raises(DecryptionError):
        crypto.decrypt_response(data_key, poll_id, rid, flipped, nonce)


def test_wrong_master_key_does_not_unwrap(master, ids):
    poll_id, _ = ids
    _, wrapped = crypto.new_poll_key(master, poll_id)
    with pytest.raises(DecryptionError):
        crypto.unwrap_key(os.urandom(32), poll_id, wrapped)


def test_wrapped_key_moved_to_another_poll_does_not_unwrap(master, ids):
    poll_id, _ = ids
    _, wrapped = crypto.new_poll_key(master, poll_id)
    with pytest.raises(DecryptionError):
        crypto.unwrap_key(master, uuid.uuid4(), wrapped)


def test_shredded_key_cannot_decrypt(master, ids):
    poll_id, _ = ids
    with pytest.raises(KeyShreddedError):
        crypto.unwrap_key(master, poll_id, None)


def test_errors_carry_no_content(master, ids):
    poll_id, rid = ids
    data_key, _ = crypto.new_poll_key(master, poll_id)
    ct, nonce = crypto.encrypt_response(data_key, poll_id, rid, TEXT)
    with pytest.raises(DecryptionError) as err:
        crypto.decrypt_response(data_key, poll_id, uuid.uuid4(), ct, nonce)
    assert "pool" not in str(err.value) and err.value.__cause__ is None


def test_fresh_keys_and_nonces(master, ids):
    poll_id, rid = ids
    k1, w1 = crypto.new_poll_key(master, poll_id)
    k2, w2 = crypto.new_poll_key(master, poll_id)
    assert k1 != k2 and w1 != w2 and len(k1) == 32
    (c1, n1), (c2, n2) = (crypto.encrypt_response(k1, poll_id, rid, TEXT) for _ in range(2))
    assert n1 != n2 and c1 != c2 and len(n1) == crypto.NONCE_BYTES
