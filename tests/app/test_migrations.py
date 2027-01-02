"""The Alembic migration builds the same schema as app/models.py."""

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text

from app.db import make_engine
from app.models import Base
from app.serve import migrate
from pipeline.config import REPO_ROOT


def _config(connection) -> Config:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.attributes["connection"] = connection
    cfg.attributes["configure_logger"] = False
    return cfg


@pytest.fixture
def migrated(db_url):
    engine = make_engine(db_url)
    with engine.begin() as conn:
        command.upgrade(_config(conn), "head")
    yield engine
    engine.dispose()


def test_upgrade_matches_models(migrated):
    with migrated.connect() as conn:
        ctx = MigrationContext.configure(conn, opts={"compare_type": True})
        diff = compare_metadata(ctx, Base.metadata)
    assert diff == []


def test_serve_can_bring_the_database_up_to_date(db_url):
    migrate(db_url)
    migrate(db_url)  # a second start changes nothing
    engine = make_engine(db_url)
    with engine.connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    engine.dispose()


def test_downgrade_removes_everything(migrated):
    with migrated.begin() as conn:
        command.downgrade(_config(conn), "base")
    assert set(inspect(migrated).get_table_names()) <= {"alembic_version"}


def test_existing_polls_are_numbered_per_organiser_in_creation_order(db_url):
    engine = make_engine(db_url)
    with engine.begin() as conn:
        command.upgrade(_config(conn), "0005")
        conn.execute(text("INSERT INTO organisers (id, email, created_on) VALUES "
                          "(gen_random_uuid(), 'a@example.test', '2026-12-01'), "
                          "(gen_random_uuid(), 'b@example.test', '2026-12-01')"))
        for email, question, day in [("a", "second", "2026-12-03"), ("a", "first", "2026-12-02"), ("b", "only", "2026-12-04")]:
            conn.execute(text("INSERT INTO polls (id, question, status, n_invited, owner_id, emailed_all, created_on) "
                              "SELECT gen_random_uuid(), :q, 'open', 5, id, false, :d FROM organisers WHERE email = :e"),
                         {"q": question, "d": day, "e": f"{email}@example.test"})
        command.upgrade(_config(conn), "head")
        numbers = dict(conn.execute(text("SELECT question, number FROM polls")).all())
    engine.dispose()
    assert numbers == {"first": 0, "second": 1, "only": 0}
