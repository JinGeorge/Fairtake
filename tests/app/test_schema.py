"""Schema rules from app spec §3, checked on the live database schema."""

import pytest
from sqlalchemy import Date, DateTime, Time, inspect

from app.models import Base

TIME_HINTS = ("_at", "_on", "time", "date", "created", "updated", "seen")


@pytest.fixture
def insp(engine):
    return inspect(engine)


def test_all_tables_exist(insp):
    assert set(insp.get_table_names()) >= {
        "polls", "organisers", "login_tokens", "sessions", "invites",
        "responses", "reports", "share_links", "jobs", "poll_events", "poll_members",
    }


def test_invites_and_responses_are_not_linked(insp):
    for table, other in (("invites", "responses"), ("responses", "invites")):
        assert all(fk["referred_table"] != other for fk in insp.get_foreign_keys(table))
    invite_cols = {c["name"] for c in insp.get_columns("invites")}
    response_cols = {c["name"] for c in insp.get_columns("responses")}
    # Both belong to a poll; nothing else is shared.
    assert invite_cols & response_cols == {"poll_id"}


def test_member_lists_are_not_linked_to_invites_or_responses(insp):
    assert {fk["referred_table"] for fk in insp.get_foreign_keys("poll_members")} == {"polls"}
    assert all("poll_members" not in {fk["referred_table"] for fk in insp.get_foreign_keys(t)}
               for t in ("invites", "responses"))


def test_invites_have_no_used_flag(insp):
    # A used invite is deleted: a "used" flag set in the submit transaction
    # would share its xmin with the response (app spec §3).
    assert {c["name"] for c in insp.get_columns("invites")} == {"token_hash", "poll_id"}


@pytest.mark.parametrize("table", ["invites", "responses"])
def test_no_timing_columns(table):
    for col in Base.metadata.tables[table].columns:
        assert not isinstance(col.type, (Date, DateTime, Time)), col.name
        assert not any(h in col.name for h in TIME_HINTS), col.name
        assert col.server_default is None and col.server_onupdate is None


def test_response_id_is_a_uuid_not_a_sequence():
    col = Base.metadata.tables["responses"].c.id
    assert col.type.python_type.__name__ == "UUID"
    assert col.autoincrement in (False, "auto") and col.identity is None and col.server_default is None


@pytest.mark.parametrize("table, column", [
    ("invites", "token_hash"), ("login_tokens", "token_hash"),
    ("sessions", "id_hash"), ("share_links", "token_hash"),
])
def test_token_columns_hold_hashes(table, column):
    assert Base.metadata.tables[table].c[column].type.length == 64


def test_responses_hold_no_text_column():
    cols = Base.metadata.tables["responses"].columns
    assert {c.name for c in cols} == {"id", "poll_id", "ciphertext", "nonce"}
