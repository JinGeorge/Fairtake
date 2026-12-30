"""App test fixtures.

Database tests run on Postgres only, the database the app is deployed on
(app spec §10). Point ``FAIRTAKE_TEST_DATABASE_URL`` at a database used only
for tests: its tables are dropped and recreated for each test. It is read from
the environment, or else from ``.env`` (only this one value is read from it).
Locally, ``docker compose up -d db`` provides one (see .env.example). Without
it, database tests are skipped, except in CI, where they fail.
"""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import text

from app import crypto
from app.db import make_engine, make_sessionmaker
from app.models import Base, Organiser, Poll
from app.polls import create_poll
from pipeline.config import REPO_ROOT, load_config

TEST_DB_VAR = "FAIRTAKE_TEST_DATABASE_URL"


def _test_db_url() -> str:
    url = os.environ.get(TEST_DB_VAR, "").strip()
    if url:
        return url
    try:
        from dotenv import dotenv_values
    except ImportError:  # pragma: no cover
        return ""
    return (dotenv_values(REPO_ROOT / ".env").get(TEST_DB_VAR) or "").strip()


PG_URL = _test_db_url()
NO_DB_MESSAGE = "FAIRTAKE_TEST_DATABASE_URL is not set (run `docker compose up -d db`, see .env.example)"


def _reset(engine) -> None:
    Base.metadata.drop_all(engine)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS alembic_version"))


@pytest.fixture
def db_url():
    if not PG_URL:
        if os.environ.get("CI"):
            pytest.fail(NO_DB_MESSAGE)
        pytest.skip(NO_DB_MESSAGE)
    engine = make_engine(PG_URL)
    if engine.dialect.name != "postgresql":
        pytest.fail("FAIRTAKE_TEST_DATABASE_URL must point at Postgres")
    _reset(engine)
    yield PG_URL
    _reset(engine)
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
def sessions(engine):
    """A session factory, for code that opens its own sessions (web app, threads)."""
    return make_sessionmaker(engine)


@pytest.fixture
def app_cfg():
    """The app settings, but polls may be small: most tests need only a link or two."""
    return load_config().app.model_copy(update={"min_links_per_poll": 1})


@pytest.fixture
def owner(session):
    o = Organiser(email=f"{uuid.uuid4().hex[:8]}@example.test")
    session.add(o)
    session.commit()
    return o


@pytest.fixture
def new_poll(session, master_key, app_cfg, owner):
    """Create a poll through the service; return (poll_id, plain tokens)."""

    def _make(n_links: int = 3, question: str = "Should the pool open later?", **kwargs):
        created = create_poll(session, master_key, app_cfg, owner_id=owner.id, question=question,
                              n_links=n_links, **kwargs)
        return created.poll_id, created.tokens

    return _make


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
