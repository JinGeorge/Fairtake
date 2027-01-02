"""The Analyse worker (app spec §7, §10): ``python -m app.worker``.

Each round it first deletes expired demo workspaces (``app.demo``), then:
1. closes open polls whose closing time has passed;
2. fails running jobs whose worker died, so they can be retried;
3. shreds polls past their retention time (``app.retention_days``);
4. emails queued member links (``app.members``);
5. deletes organisers with no polls, live session or live sign-in link;
6. claims the oldest queued job and runs it, or sleeps for
   ``app.worker_interval_s``.

Several workers can run at once: a job is claimed with ``SKIP LOCKED`` and
held by an advisory lock on the worker's own connection.

The LLM cache is always off here, whatever ``config.yaml`` says: the eval
cache writes prompts (response text) to disk (app spec §4).

Logs name jobs by id and failures by error type only; never response text.
"""

from __future__ import annotations

import argparse
import logging
import sys
import threading
import time

from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.analyse import claim_next_job, fail_orphaned_jobs, release_job, run_job
from app.auth import prune_organisers
from app.db import make_engine, make_sessionmaker
from app.demo import delete_expired_workspaces
from app.email import OpenMail, make_open_mail
from app.members import send_due
from app.polls import close_expired_polls
from app.retention import shred_due
from app.settings import AppSettings, SettingsError, load_settings
from pipeline.llm import LLMClient

log = logging.getLogger("app.worker")


def make_client(settings: AppSettings) -> LLMClient:
    return LLMClient(settings.config.llm, cache_dir=None)


def run_once(engine: Engine, sessions: sessionmaker[Session], settings: AppSettings, client: LLMClient,
             open_mail: OpenMail | None = None) -> bool:
    """One round. Returns True if a job was run."""
    with sessions() as session:
        expired = delete_expired_workspaces(session)
        closed = close_expired_polls(session)
        orphaned = fail_orphaned_jobs(session)
        shredded = shred_due(session, settings.config.app.retention_days)
        pruned = prune_organisers(session)
        sent, given_up = send_due(session, settings.master_key, settings.config.app,
                                  open_mail or make_open_mail(settings))
    if expired:
        log.info("deleted %d expired demo workspaces", expired)
    for poll_id in closed:
        log.info("closed poll %s", poll_id)
    for job_id in orphaned:
        log.warning("job %s had no live worker; marked failed", job_id)
    for poll_id in shredded:
        log.info("shredded poll %s (retention time passed)", poll_id)
    if pruned:
        log.info("deleted %d unused organisers", pruned)
    if sent or given_up:
        log.info("member emails: %d sent, %d failed", sent, given_up)

    with engine.connect() as conn:
        job_id = claim_next_job(conn)
        if job_id is None:
            return False
        log.info("job %s claimed", job_id)
        try:
            run_job(sessions, settings, job_id, client)
        finally:
            release_job(conn, job_id)
    return True


def run_worker(settings: AppSettings, *, once: bool = False) -> None:
    engine = make_engine(settings.database_url)
    sessions = make_sessionmaker(engine)
    client = make_client(settings)
    interval = settings.config.app.worker_interval_s
    try:
        while True:
            ran = run_once(engine, sessions, settings, client)
            if once:
                return
            if not ran:
                time.sleep(interval)
    finally:
        engine.dispose()


def start_in_background(settings: AppSettings, retry_s: float = 10.0) -> threading.Thread:
    """Run the worker inside the web process, for a host with no separate worker (``app.serve --with-worker``).

    An error (the database waking up, for example) ends the round, not the worker.
    """
    def loop() -> None:
        while True:
            try:
                run_worker(settings)
            except Exception as e:  # noqa: BLE001 - type only: a message could hold response text
                log.warning("worker stopped: %s; starting again", type(e).__name__)
                time.sleep(retry_s)

    thread = threading.Thread(target=loop, name="worker", daemon=True)
    thread.start()
    return thread


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.worker", description="Run queued Analyse jobs")
    p.add_argument("--once", action="store_true", help="run one round, then exit")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        settings = load_settings()
    except SettingsError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    try:
        run_worker(settings, once=args.once)
    except KeyboardInterrupt:
        log.info("stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
