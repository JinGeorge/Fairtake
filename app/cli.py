"""Organiser commands from the command line (app spec §11). The web pages (``/polls``) do the same.

    python -m app.cli create-poll --owner you@example.org --question "..." --links 40
    python -m app.cli publish <poll id>
    python -m app.cli close <poll id>
    python -m app.cli close-expired
    python -m app.cli count <poll id>
    python -m app.cli analyse <poll id> [--rerun-reason "..."]
    python -m app.cli job <poll id>
    python -m app.cli create-share-link <poll id>
    python -m app.cli revoke-share-links <poll id>
    python -m app.cli shred <poll id>
    python -m app.cli shred-expired

``analyse`` only queues the run; ``python -m app.worker`` runs it.

``create-poll`` prints each member link once, on standard output (or writes
them to ``--csv``). The organiser's poll page also shows them while the poll is open.
``create-share-link`` likewise prints a new report link once.
"""

from __future__ import annotations

import argparse
import csv
import sys
import uuid
from datetime import datetime

from sqlalchemy import select

from app.analyse import request_analyse
from app.db import make_engine, make_sessionmaker
from app.models import Job
from app.polls import (
    PollError,
    close_expired_polls,
    close_poll,
    create_poll,
    get_or_create_organiser,
    member_link,
    publish_poll,
    response_count,
)
from app.settings import AppSettings, SettingsError, load_settings
from app.retention import shred_due, shred_poll
from app.share import create_share_link, report_link, revoke_share_links


def _parse_time(value: str) -> datetime:
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError("use ISO 8601, e.g. 2026-12-20T18:00+11:00") from None
    if when.tzinfo is None:
        raise argparse.ArgumentTypeError("add a time zone, e.g. 2026-12-20T18:00+11:00")
    return when


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m app.cli", description="Fairtake organiser commands")
    sub = p.add_subparsers(dest="command", required=True)

    c = sub.add_parser("create-poll", help="create a poll and print its member links")
    c.add_argument("--owner", required=True, help="organiser email (created if new)")
    c.add_argument("--question", required=True)
    c.add_argument("--sub-question", action="append", default=[], dest="sub_questions",
                   help="optional; repeat for several")
    c.add_argument("--links", type=int, required=True, help="number of member links")
    c.add_argument("--closes-at", type=_parse_time, help="ISO 8601 with a time zone")
    c.add_argument("--draft", action="store_true", help="create without opening; links work after `publish`")
    c.add_argument("--csv", help="write the links to this CSV file instead of printing them")

    for name, help_ in (("publish", "open a draft poll"), ("close", "close an open poll"),
                        ("count", "show the response count")):
        s = sub.add_parser(name, help=help_)
        s.add_argument("poll_id", type=uuid.UUID)
    sub.add_parser("close-expired", help="close every open poll past its closing time")

    a = sub.add_parser("analyse", help="queue the Analyse run for a closed poll")
    a.add_argument("poll_id", type=uuid.UUID)
    a.add_argument("--rerun-reason", help="needed to re-run an analysed poll; logged")
    j = sub.add_parser("job", help="show the latest Analyse job of a poll")
    j.add_argument("poll_id", type=uuid.UUID)
    r = sub.add_parser("create-share-link", help="make a report link for a poll and print it")
    r.add_argument("poll_id", type=uuid.UUID)
    v = sub.add_parser("revoke-share-links", help="stop every report link of a poll")
    v.add_argument("poll_id", type=uuid.UUID)
    s = sub.add_parser("shred", help="delete a poll's responses and data key now (needs a report)")
    s.add_argument("poll_id", type=uuid.UUID)
    sub.add_parser("shred-expired", help="shred every poll past its retention time")
    return p


def run(argv: list[str], settings: AppSettings) -> int:
    args = _parser().parse_args(argv)
    engine = make_engine(settings.database_url)
    try:
        with make_sessionmaker(engine)() as session:
            return _dispatch(args, session, settings)
    except PollError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()


def _dispatch(args, session, settings: AppSettings) -> int:
    cfg = settings.config.app
    if args.command == "create-poll":
        owner = get_or_create_organiser(session, args.owner)
        created = create_poll(session, settings.master_key, cfg, owner_id=owner.id, question=args.question,
                              sub_questions=args.sub_questions, n_links=args.links,
                              closes_at=args.closes_at, publish=not args.draft)
        links = [member_link(cfg.base_url, t) for t in created.tokens]
        if args.csv:
            with open(args.csv, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["link"])
                w.writerows([link] for link in links)
        else:
            print("\n".join(links))
        state = "draft (run `publish` to open it)" if args.draft else "open"
        where = f" to {args.csv}" if args.csv else ""
        print(f"poll {created.poll_id}: {len(links)} links{where}, {state}. "
              "The poll page shows them while it is open.", file=sys.stderr)
    elif args.command == "publish":
        publish_poll(session, args.poll_id)
        print(f"poll {args.poll_id} is open", file=sys.stderr)
    elif args.command == "close":
        n = close_poll(session, args.poll_id)
        print(f"poll {args.poll_id} is closed with {n} responses", file=sys.stderr)
    elif args.command == "close-expired":
        closed = close_expired_polls(session)
        print(f"closed {len(closed)} polls", file=sys.stderr)
    elif args.command == "count":
        print(response_count(session, args.poll_id))
    elif args.command == "analyse":
        job = request_analyse(session, args.poll_id, rerun_reason=args.rerun_reason)
        print(f"job {job.id} queued; `python -m app.worker` runs it", file=sys.stderr)
    elif args.command == "job":
        job = session.scalars(select(Job).where(Job.poll_id == args.poll_id)
                              .order_by(Job.created_at.desc()).limit(1)).one_or_none()
        if job is None:
            print("no jobs", file=sys.stderr)
            return 1
        detail = job.stage or job.error or ""
        print(f"{job.id} {job.status} {detail}".rstrip())
    elif args.command == "create-share-link":
        print(report_link(cfg.base_url, create_share_link(session, args.poll_id)))
        print("Anyone with this link can read the report. It can't be shown again.", file=sys.stderr)
    elif args.command == "revoke-share-links":
        n = revoke_share_links(session, args.poll_id)
        print(f"revoked {n} report links", file=sys.stderr)
    elif args.command == "shred":
        n = shred_poll(session, args.poll_id, automatic=False)
        print(f"deleted {n} responses and the data key of poll {args.poll_id}", file=sys.stderr)
    elif args.command == "shred-expired":
        shredded = shred_due(session, cfg.retention_days)
        print(f"shredded {len(shredded)} polls", file=sys.stderr)
    return 0


def main() -> int:
    try:
        settings = load_settings()
    except SettingsError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return run(sys.argv[1:], settings)


if __name__ == "__main__":
    raise SystemExit(main())
