"""Alembic environment.

The database URL comes, in order, from a connection passed by the caller
(``config.attributes["connection"]``, used by tests), ``sqlalchemy.url`` set
on the config, or ``FAIRTAKE_DATABASE_URL`` (process environment or ``.env``).
It is never written to alembic.ini, since it can hold a password.
"""

from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context

from app.db import make_engine
from app.models import Base
from app.settings import DATABASE_URL_VAR, DEFAULT_DEV_DATABASE_URL
from pipeline.config import REPO_ROOT

config = context.config
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _url() -> str:
    url = config.get_main_option("sqlalchemy.url")
    if url:
        return url
    try:
        from dotenv import load_dotenv
    except ImportError:  # pragma: no cover
        pass
    else:
        load_dotenv(REPO_ROOT / ".env")
    return os.environ.get(DATABASE_URL_VAR) or DEFAULT_DEV_DATABASE_URL


def _configure(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=connection.dialect.name == "sqlite",
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_offline() -> None:
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True,
                      dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        _configure(connection)
        return
    engine = make_engine(_url())
    with engine.connect() as conn:
        _configure(conn)
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
