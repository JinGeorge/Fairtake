"""The Alembic migration builds the same schema as app/models.py."""

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import inspect

from app.db import make_engine
from app.models import Base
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


def test_downgrade_removes_everything(migrated):
    with migrated.begin() as conn:
        command.downgrade(_config(conn), "base")
    assert set(inspect(migrated).get_table_names()) <= {"alembic_version"}
