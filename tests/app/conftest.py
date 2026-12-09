"""App test fixtures.

Every database test runs on SQLite. It also runs on Postgres when
``FAIRTAKE_TEST_DATABASE_URL`` is set (``docker compose up -d db``); the
tables in that database are dropped and recreated for each test, so point it
at a database used only for tests.
"""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import text

from app import crypto
from app.db import make_engine, make_sessionmaker
from app.models import Base, Organiser, Poll

PG_URL = os.environ.get("FAIRTAKE_TEST_DATABASE_URL", "").strip()
BACKENDS = ["sqlite"] + (["postgres"] if PG_URL else [])


def _reset_postgres(engine) -> None:
    Base.metadata.drop_all(engine)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS alembic_version"))


@pytest.fixture(params=BACKENDS)
def db_url(request, tmp_path):
    if request.param == "sqlite":
        yield f"sqlite:///{(tmp_path / 'app.db').as_posix()}"
        return
    engine = make_engine(PG_URL)
    _reset_postgres(engine)
    engine.dispose()
    yield PG_URL
    engine = make_engine(PG_URL)
    _reset_postgres(engine)
    engine.dispose()


@pytest.fixture
def engine(db_url):
    eng = make_engine(db_url)
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def session(engine):
    with make_sessionmaker(engine)() as s:
        yield s


@pytest.fixture
def master_key() -> bytes:
    return os.urandom(32)


@pytest.fixture
def make_poll(session, master_key):
    """Create an organiser and a poll with a wrapped data key; return (poll, data_key)."""

    def _make(question: str = "Should the pool open later?") -> tuple[Poll, bytes]:
        owner = Organiser(email=f"{uuid.uuid4().hex[:8]}@example.test")
        session.add(owner)
        session.flush()
        poll_id = uuid.uuid4()
        data_key, wrapped = crypto.new_poll_key(master_key, poll_id)
        poll = Poll(id=poll_id, question=question, owner_id=owner.id, wrapped_key=wrapped, status="open")
        session.add(poll)
        session.flush()
        return poll, data_key

    return _make
