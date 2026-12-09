"""Run the web app: ``python -m app.serve [--host 127.0.0.1] [--port 8000]``.

Logging is set up first, so every log line is redacted (app spec §3.4), and
uvicorn's access log, which records IP addresses, is off.
"""

from __future__ import annotations

import argparse
import sys

import uvicorn

from app.logs import configure_logging
from app.main import create_app
from app.settings import SettingsError, load_settings


def main() -> int:
    p = argparse.ArgumentParser(prog="python -m app.serve")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    args = p.parse_args()
    configure_logging()
    try:
        settings = load_settings()
    except SettingsError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    uvicorn.run(create_app(settings), host=args.host, port=args.port, access_log=False,
                log_config=None, server_header=False, date_header=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
