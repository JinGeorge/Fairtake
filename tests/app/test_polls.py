"""Poll lifecycle (app spec §6) and the close-time rewrite (app spec §3)."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from app import crypto
from app.models import Invite, Poll, PollEvent, Response
from app.polls import (
    PollError,
    close_expired_polls,
    close_poll,
    create_poll,
    is_accepting,
    publish_poll,
    response_count,
)
from app.responses import LinkState, Outcome, open_link, submit
from app.tokens import hash_token

MAX = 1000


def _xmins(session, table: str, poll_id) -> list[str]:
    return session.execute(text(f"SELECT xmin::text FROM {table} WHERE poll_id = :p"), {"p": poll_id}).scalars().all()


def test_create_stores_hashes_and_opens(session, new_poll):
    poll_id, tokens = new_poll(n_links=4)
    poll = session.get(Poll, poll_id)
    assert poll.status == "open" and poll.n_invited == 4 and poll.wrapped_key
    stored = set(session.scalars(select(Invite.token_hash).where(Invite.poll_id == poll_id)))
    assert stored == {hash_token(t) for t in tokens}
    assert len(set(tokens)) == 4
    events = session.scalars(select(PollEvent.event).where(PollEvent.poll_id == poll_id)).all()
    assert sorted(events) == ["created", "opened"]


def test_draft_links_work_only_after_publish(session, master_key, new_poll):
    poll_id, (token,) = new_poll(n_links=1, publish=False)
    assert open_link(session, token)[0] is LinkState.CLOSED
    assert submit(session, master_key, token, "Yes", MAX) is Outcome.CLOSED
    publish_poll(session, poll_id)
    assert submit(session, master_key, token, "Yes", MAX) is Outcome.ACCEPTED
    with pytest.raises(PollError):
        publish_poll(session, poll_id)


@pytest.mark.parametrize("kwargs, message", [
    ({"question": "   "}, "empty"),
    ({"question": "x" * 501}, "longer than"),
    ({"n_links": 0}, "at least"),
    ({"n_links": 1001}, "at most 200 member links"),
    ({"sub_questions": ["a", " "]}, "empty"),
    ({"sub_questions": [f"s{i}" for i in range(6)]}, "at most"),
    ({"closes_at": datetime(2020, 1, 1, tzinfo=UTC)}, "past"),
    ({"closes_at": datetime(2099, 1, 1)}, "time zone"),
])
def test_create_rejects_bad_input(session, master_key, app_cfg, owner, kwargs, message):
    args = {"question": "Q?", "n_links": 2} | kwargs
    with pytest.raises(PollError, match=message):
        create_poll(session, master_key, app_cfg, owner_id=owner.id, **args)


def test_create_normalises_whitespace(session, new_poll):
    poll_id, _ = new_poll(question="  Should   the pool\nopen later? ", sub_questions=[" Weekends? "])
    poll = session.get(Poll, poll_id)
    assert poll.question == "Should the pool open later?" and poll.sub_questions == ["Weekends?"]


def test_close_deletes_invites_and_stops_links(session, master_key, new_poll):
    poll_id, tokens = new_poll(n_links=3)
    assert submit(session, master_key, tokens[0], "Later please", MAX) is Outcome.ACCEPTED
    assert close_poll(session, poll_id) == 1
    assert session.get(Poll, poll_id).status == "closed"
    assert session.scalars(select(Invite).where(Invite.poll_id == poll_id)).all() == []
    assert submit(session, master_key, tokens[1], "Too late", MAX) is Outcome.INVALID_LINK
    with pytest.raises(PollError):
        close_poll(session, poll_id)


def test_close_hides_arrival_order_from_xmin(session, master_key, new_poll):
    poll_id, tokens = new_poll(n_links=5)
    for i, t in enumerate(tokens):
        assert submit(session, master_key, t, f"view {i}", MAX) is Outcome.ACCEPTED
    # Before closing, each response has its own transaction id: arrival order is readable.
    assert len(set(_xmins(session, "responses", poll_id))) == 5
    close_poll(session, poll_id)
    assert len(set(_xmins(session, "responses", poll_id))) == 1


def test_close_keeps_every_response_readable(session, master_key, new_poll):
    poll_id, tokens = new_poll(n_links=4)
    texts = {f"view number {i}" for i in range(4)}
    for t, body in zip(tokens, sorted(texts)):
        submit(session, master_key, t, body, MAX)
    ids_before = set(session.scalars(select(Response.id).where(Response.poll_id == poll_id)))
    close_poll(session, poll_id)
    poll = session.get(Poll, poll_id)
    key = crypto.unwrap_key(master_key, poll_id, poll.wrapped_key)
    rows = session.scalars(select(Response).where(Response.poll_id == poll_id)).all()
    assert {r.id for r in rows} == ids_before
    assert {crypto.decrypt_response(key, poll_id, r.id, r.ciphertext, r.nonce) for r in rows} == texts
    assert response_count(session, poll_id) == 4


def test_close_expired_closes_only_due_polls(session, new_poll):
    now = datetime.now(UTC)
    due, _ = new_poll(closes_at=now + timedelta(minutes=5))
    later, _ = new_poll(closes_at=now + timedelta(days=5))
    never, _ = new_poll()
    assert close_expired_polls(session, now=now + timedelta(minutes=10)) == [due]
    statuses = {pid: session.get(Poll, pid).status for pid in (due, later, never)}
    assert statuses == {due: "closed", later: "open", never: "open"}
    detail = session.scalars(select(PollEvent.detail).where(PollEvent.poll_id == due,
                                                            PollEvent.event == "closed")).one()
    assert detail == "automatic"


def test_is_accepting_respects_closing_time():
    now = datetime.now(UTC)
    poll = Poll(id=uuid.uuid4(), question="Q", status="open", closes_at=now)
    assert not is_accepting(poll, now)
    assert is_accepting(poll, now - timedelta(seconds=1))
