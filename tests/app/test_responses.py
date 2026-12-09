"""Submitting a response (app spec §3, §11 step 2)."""

import threading
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Engine, MetaData, select, text

from app import crypto
from app.models import Invite, Poll, Response
from app.responses import LinkState, Outcome, open_link, submit
from app.tokens import hash_token, new_token

MAX = 1000


def _snapshot(engine: Engine) -> dict[str, set[tuple]]:
    """Every row of every table, as raw values."""
    meta = MetaData()
    meta.reflect(engine)
    with engine.connect() as conn:
        return {t.name: {tuple(r) for r in conn.execute(select(t))} for t in meta.sorted_tables}


def _decrypt_all(session, master_key, poll_id) -> list[str]:
    poll = session.get(Poll, poll_id)
    key = crypto.unwrap_key(master_key, poll_id, poll.wrapped_key)
    rows = session.scalars(select(Response).where(Response.poll_id == poll_id)).all()
    return [crypto.decrypt_response(key, poll_id, r.id, r.ciphertext, r.nonce) for r in rows]


def test_submit_stores_encrypted_and_uses_up_link(session, master_key, new_poll):
    poll_id, (token, other) = new_poll(n_links=2)
    assert open_link(session, token)[0] is LinkState.OPEN
    assert submit(session, master_key, token, "  Keep it open until 10pm.  ", MAX) is Outcome.ACCEPTED
    assert _decrypt_all(session, master_key, poll_id) == ["Keep it open until 10pm."]
    remaining = session.scalars(select(Invite.token_hash).where(Invite.poll_id == poll_id)).all()
    assert remaining == [hash_token(other)]
    assert submit(session, master_key, token, "Again", MAX) is Outcome.INVALID_LINK
    assert len(_decrypt_all(session, master_key, poll_id)) == 1


@pytest.mark.parametrize("token", ["", "short", "not a token at all!", "é" * 22, new_token()])
def test_unknown_and_malformed_links_are_invalid(session, master_key, token):
    assert open_link(session, token) == (LinkState.INVALID, None)
    assert submit(session, master_key, token, "Hello", MAX) is Outcome.INVALID_LINK


def test_used_link_looks_like_a_link_that_never_existed(session, master_key, new_poll):
    _, (token,) = new_poll(n_links=1)
    submit(session, master_key, token, "Yes", MAX)
    assert open_link(session, token) == open_link(session, new_token())


@pytest.mark.parametrize("body, outcome", [("", Outcome.EMPTY), ("   \r\n ", Outcome.EMPTY),
                                           ("x" * (MAX + 1), Outcome.TOO_LONG)])
def test_bad_text_does_not_use_up_link(session, master_key, new_poll, body, outcome):
    _, (token,) = new_poll(n_links=1)
    assert submit(session, master_key, token, body, MAX) is outcome
    assert open_link(session, token)[0] is LinkState.OPEN


def test_crlf_counts_as_one_character(session, master_key, new_poll):
    poll_id, (token,) = new_poll(n_links=1)
    body = ("a" * 9 + "\r\n") * 100  # 1,000 characters once CRLF is one newline
    assert submit(session, master_key, token, body, MAX) is Outcome.ACCEPTED
    assert len(_decrypt_all(session, master_key, poll_id)[0]) == MAX - 1  # trailing newline stripped


def test_closed_poll_rejects_and_keeps_link(session, master_key, new_poll):
    poll_id, (token,) = new_poll(n_links=1)
    session.get(Poll, poll_id).status = "closed"
    session.commit()
    assert open_link(session, token)[0] is LinkState.CLOSED
    assert submit(session, master_key, token, "Yes", MAX) is Outcome.CLOSED
    assert session.get(Invite, hash_token(token)) is not None


def test_poll_past_closing_time_rejects_before_status_changes(session, master_key, new_poll):
    poll_id, (token,) = new_poll(n_links=1, closes_at=datetime.now(UTC) + timedelta(minutes=1))
    later = datetime.now(UTC) + timedelta(minutes=2)
    assert session.get(Poll, poll_id).status == "open"
    assert open_link(session, token, now=later)[0] is LinkState.CLOSED
    assert submit(session, master_key, token, "Yes", MAX, now=later) is Outcome.CLOSED


def test_submit_writes_nothing_correlatable(engine, session, master_key, new_poll):
    """The only change: one invite row gone, one response row added. Nothing else."""
    poll_id, (token, _) = new_poll(n_links=2)
    before = _snapshot(engine)
    assert submit(session, master_key, token, "My view", MAX) is Outcome.ACCEPTED
    after = _snapshot(engine)
    for table in before:
        if table in ("invites", "responses"):
            continue
        assert before[table] == after[table], table
    assert len(before["invites"] - after["invites"]) == 1 and after["invites"] <= before["invites"]
    added = after["responses"] - before["responses"]
    assert len(added) == 1 and before["responses"] <= after["responses"]
    # No remaining invite shares a transaction id with any response.
    with engine.connect() as conn:
        invite_x = set(conn.execute(text("SELECT xmin::text FROM invites")).scalars())
        response_x = set(conn.execute(text("SELECT xmin::text FROM responses")).scalars())
    assert invite_x.isdisjoint(response_x)


def test_two_submits_at_once_store_one_response(sessions, master_key, new_poll):
    rounds = 8
    poll_id, tokens = new_poll(n_links=rounds)
    for token in tokens:
        barrier = threading.Barrier(2)
        results: list[Outcome] = []

        def go(body: str) -> None:
            with sessions() as s:
                barrier.wait()
                results.append(submit(s, master_key, token, body, MAX))

        threads = [threading.Thread(target=go, args=(b,)) for b in ("first", "second")]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        assert sorted(r.value for r in results) == ["accepted", "invalid_link"]
    with sessions() as s:
        assert len(_decrypt_all(s, master_key, poll_id)) == rounds
