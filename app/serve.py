"""Run the web app: ``python -m app.serve [--host 127.0.0.1] [--port N] [--with-worker] [--migrate]``.

The port comes from ``app.base_url`` in config.yaml unless ``--port`` is given, so the
links the app makes open the app itself.

Logging is set up first, so every log line is redacted (app spec §3.4), and
uvicorn's access log, which records IP addresses, is off.
"""

from __future__ import annotations

import argparse
import sys
from urllib.parse import urlsplit

import uvicorn

from app.db import make_engine
from app.logs import configure_logging
from app.main import create_app
from app.settings import SettingsError, load_settings
from app.worker import make_client, start_in_background
from pipeline.config import REPO_ROOT


def default_port(base_url: str) -> int:
    """The port in ``base_url``, or 8000 when it has none (behind a proxy, for example)."""
    return urlsplit(base_url).port or 8000


def migrate(database_url: str) -> None:
    """``alembic upgrade head``, in this process: a second Python start takes long on a small free host."""
    from alembic import command
    from alembic.config import Config

    config = Config(str(REPO_ROOT / "alembic.ini"))
    config.attributes["configure_logger"] = False  # keep the redacting log handler
    engine = make_engine(database_url)
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
    engine.dispose()


def main() -> int:
    p = argparse.ArgumentParser(prog="python -m app.serve")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=None, help="default: the port in app.base_url")
    p.add_argument("--with-worker", action="store_true", help="also run the worker, in this process")
    p.add_argument("--migrate", action="store_true", help="first bring the database up to date")
    args = p.parse_args()
    configure_logging()
    try:
        settings = load_settings()
    except SettingsError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if args.migrate:
        migrate(settings.database_url)
    if args.with_worker:
        try:
            make_client(settings)  # a missing API key should stop the start, not every analysis
        except Exception as e:  # noqa: BLE001
            print(f"error: the worker can't start: {e}", file=sys.stderr)
            return 2
        start_in_background(settings)
    uvicorn.run(create_app(settings), host=args.host, port=args.port or default_port(settings.config.app.base_url), access_log=False,
                log_config=None, server_header=False, date_header=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
