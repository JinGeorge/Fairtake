"""What actually lands in the database (app spec §3, §4, §11.1)."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Engine, MetaData, select
from sqlalchemy.exc import IntegrityError

from app import crypto
from app.models import Invite, Job, LoginToken, OrganiserSession, Poll, Response, ShareLink
from app.tokens import hash_token, new_token

SECRET_TEXTS = [
    "Unit 12B here: the gate code 4471 is shared with half the street.",
    "Café hours — please keep the pool open until 10pm on weekends.",
]


def _all_values(engine: Engine):
    """Every value in every table, read back through a raw query."""
    meta = MetaData()
    meta.reflect(engine)
    with engine.connect() as conn:
        for table in meta.sorted_tables:
            for row in conn.execute(select(table)):
                yield from row


def _as_bytes(value) -> bytes:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    return str(value).encode("utf-8")


def _store_responses(session, make_poll, texts):
    poll, data_key = make_poll()
    for t in texts:
        rid = uuid.uuid4()
        ct, nonce = crypto.encrypt_response(data_key, poll.id, rid, t)
        session.add(Response(id=rid, poll_id=poll.id, ciphertext=ct, nonce=nonce))
    session.commit()
    return poll


def test_database_holds_no_plaintext(engine, session, make_poll):
    _store_responses(session, make_poll, SECRET_TEXTS)
    needles = [t.encode("utf-8") for t in SECRET_TEXTS] + [b"gate code 4471", b"pool open until"]
    for value in _all_values(engine):
        blob = _as_bytes(value)
        assert not any(n in blob for n in needles)


def test_sqlite_file_holds_no_plaintext(engine, session, make_poll):
    if engine.dialect.name != "sqlite":
        pytest.skip("raw file check is for SQLite only")
    _store_responses(session, make_poll, SECRET_TEXTS)
    engine.dispose()
    raw = open(engine.url.database, "rb").read()
    assert b"gate code 4471" not in raw and b"pool open until" not in raw


def test_stored_response_decrypts_with_the_master_key(session, make_poll, master_key):
    poll = _store_responses(session, make_poll, SECRET_TEXTS[:1])
    stored_poll = session.get(Poll, poll.id)
    row = session.scalars(select(Response).where(Response.poll_id == poll.id)).one()
    data_key = crypto.unwrap_key(master_key, stored_poll.id, stored_poll.wrapped_key)
    assert crypto.decrypt_response(data_key, poll.id, row.id, row.ciphertext, row.nonce) == SECRET_TEXTS[0]


def test_stored_ciphertext_moved_to_another_poll_fails(session, make_poll, master_key):
    poll_a = _store_responses(session, make_poll, SECRET_TEXTS[:1])
    poll_b, _ = make_poll()
    row = session.scalars(select(Response).where(Response.poll_id == poll_a.id)).one()
    row.poll_id = poll_b.id  # someone with database access moves the row
    session.commit()
    key_b = crypto.unwrap_key(master_key, poll_b.id, session.get(Poll, poll_b.id).wrapped_key)
    with pytest.raises(crypto.DecryptionError):
        crypto.decrypt_response(key_b, poll_b.id, row.id, row.ciphertext, row.nonce)


def test_shredded_poll_cannot_be_read(session, make_poll, master_key):
    poll = _store_responses(session, make_poll, SECRET_TEXTS[:1])
    session.get(Poll, poll.id).wrapped_key = None
    session.commit()
    with pytest.raises(crypto.KeyShreddedError):
        crypto.unwrap_key(master_key, poll.id, session.get(Poll, poll.id).wrapped_key)


def test_tokens_are_stored_only_as_hashes(engine, session, make_poll):
    poll, _ = make_poll()
    later = datetime.now(UTC) + timedelta(minutes=15)
    plain = {kind: new_token() for kind in ("invite", "login", "session", "share")}
    session.add_all([
        Invite(poll_id=poll.id, token_hash=hash_token(plain["invite"])),
        LoginToken(token_hash=hash_token(plain["login"]), organiser_id=poll.owner_id, expires_at=later),
        OrganiserSession(id_hash=hash_token(plain["session"]), organiser_id=poll.owner_id, expires_at=later),
        ShareLink(poll_id=poll.id, token_hash=hash_token(plain["share"])),
    ])
    session.commit()
    values = [_as_bytes(v) for v in _all_values(engine)]
    for token in plain.values():
        assert not any(token.encode() in v for v in values)
    # The hash is what is stored, and finds the row.
    assert session.scalars(select(Invite).where(Invite.token_hash == hash_token(plain["invite"]))).one()


def test_response_ids_are_random_uuid4(session, make_poll):
    _store_responses(session, make_poll, [f"view {i}" for i in range(20)])
    ids = session.scalars(select(Response.id)).all()
    assert all(isinstance(i, uuid.UUID) and i.version == 4 for i in ids)
    assert len(set(ids)) == 20


@pytest.mark.parametrize("model, status", [(Poll, "archived"), (Job, "paused")])
def test_check_constraints_reject_unknown_status(session, make_poll, model, status):
    poll, _ = make_poll()
    row = poll if model is Poll else Job(poll_id=poll.id)
    session.add(row)
    session.flush()
    row.status = status
    with pytest.raises(IntegrityError):
        session.flush()
