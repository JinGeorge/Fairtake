"""Analyse: run the pipeline once on a closed poll (app spec §6, §7).

- ``request_analyse`` queues a job. The first run needs a closed poll (or a
  failed one, to retry); a re-run of an analysed poll needs a written reason.
- The worker (``app.worker``) claims a job with ``claim_next_job`` and runs it
  with ``run_job``.
- ``run_job`` decrypts the responses in memory only (``build_poll_input``),
  runs the pipeline, strips every per-response field (``clean_report``) and
  stores the report. Decrypted text and the pipeline's trace are never
  written anywhere.
- A failed job records the error's type only, never its message, which could
  hold response text.

Claiming takes a session-level Postgres advisory lock on the job, held by the
worker's connection until the run ends. ``fail_orphaned_jobs`` treats a
running job whose lock nobody holds as orphaned (its worker died) and fails
it, so it can be retried.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Connection, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from app import crypto
from app.models import JOB_ERROR_LEN, Job, Poll, PollEvent, Report, Response
from app.polls import PollError, response_count
from app.settings import AppSettings
from pipeline.llm import LLMClient
from pipeline.single import run_analysis
from schema.report import GROUP_TYPES
from schema.report import Report as PipelineReport
from schema.report import PollInput, ResponseIn

log = logging.getLogger(__name__)

# Progress shown on the organiser's page (jobs.stage).
STAGE_DECRYPTING = "decrypting"
STAGE_ANALYSING = "analysing"
STAGE_STORING = "storing"

ORPHANED = "WorkerStopped"  # error type for a job whose worker died mid-run

# Per-response fields stripped before a report is stored (app spec §7.4).
SUB_ISSUE_INTERNAL = ("other_ids", "not_addressed_ids", "contested_ids", "response_groups")
META_INTERNAL = ("excluded_ids", "withheld_from_summary", "notes")


class AnalyseError(RuntimeError):
    """Analyse must not run with this setup (for example an LLM cache is on)."""


def _now() -> datetime:
    return datetime.now(UTC)


def lock_key(job_id: uuid.UUID) -> int:
    """The job's advisory lock key: a signed 64-bit int from its id."""
    return int.from_bytes(job_id.bytes[:8], "big", signed=True)


# ---------------------------------------------------------------------------
# Queueing
# ---------------------------------------------------------------------------


def _report_count(session: Session, poll_id: uuid.UUID) -> int:
    return session.scalar(select(func.count()).select_from(Report).where(Report.poll_id == poll_id)) or 0


def request_analyse(session: Session, poll_id: uuid.UUID, *, rerun_reason: str | None = None) -> Job:
    """Queue an Analyse run. Commits.

    - closed, or failed (a retry: no report was stored): queues the first run;
    - analysed: queues a re-run, which needs a reason; it is logged and the
      earlier report is kept;
    - anything else is refused.
    """
    poll = session.scalars(select(Poll).where(Poll.id == poll_id).with_for_update()).one_or_none()
    if poll is None:
        raise PollError("no such poll")
    reason = " ".join((rerun_reason or "").split()) or None
    if poll.status == "analysed":
        if reason is None:
            raise PollError("the poll is already analysed; a re-run needs a reason")
    elif poll.status in ("closed", "failed"):
        if reason is not None:
            raise PollError("the poll has no report yet, so this is not a re-run")
    elif poll.status == "analysing":
        raise PollError("the poll is already being analysed")
    else:
        raise PollError(f"the poll is {poll.status}; close it first")
    if poll.wrapped_key is None:
        raise PollError("the responses have been deleted, so the poll can't be analysed again")
    if response_count(session, poll_id) == 0:
        raise PollError("the poll has no responses")

    job = Job(poll_id=poll_id, status="queued", rerun_reason=reason)
    session.add(job)
    poll.status = "analysing"
    if reason is not None:
        session.add(PollEvent(poll_id=poll_id, event="rerun_requested", detail=reason))
    session.commit()
    return job


def claim_next_job(conn: Connection, now: datetime | None = None) -> uuid.UUID | None:
    """Claim the oldest queued job, or return None. Commits.

    ``conn`` must stay open until the job has run: it holds the job's advisory
    lock (released by ``release_job``), which tells ``fail_orphaned_jobs``
    that a live worker owns the job.
    """
    with conn.begin():
        job_id = conn.scalar(select(Job.id).where(Job.status == "queued").order_by(Job.created_at)
                             .limit(1).with_for_update(skip_locked=True))
        if job_id is None:
            return None
        conn.execute(select(func.pg_advisory_lock(lock_key(job_id))))
        conn.execute(update(Job).where(Job.id == job_id)
                     .values(status="running", stage=STAGE_DECRYPTING, started_at=now or _now()))
    return job_id


def release_job(conn: Connection, job_id: uuid.UUID) -> None:
    conn.execute(select(func.pg_advisory_unlock(lock_key(job_id))))
    conn.commit()


def fail_orphaned_jobs(session: Session, now: datetime | None = None) -> list[uuid.UUID]:
    """Fail running jobs that no live worker holds (their worker died). Commits."""
    orphaned = []
    jobs = session.scalars(select(Job).where(Job.status == "running").with_for_update(skip_locked=True)).all()
    for job in jobs:
        # Held by a live worker's connection: the try fails and the job is left alone.
        if session.scalar(select(func.pg_try_advisory_xact_lock(lock_key(job.id)))):
            _fail(session, job, ORPHANED, now)
            orphaned.append(job.id)
    session.commit()
    return orphaned


# ---------------------------------------------------------------------------
# Building the input and cleaning the output
# ---------------------------------------------------------------------------


def build_poll_input(session: Session, master_key: bytes, poll: Poll) -> PollInput:
    """Decrypt the poll's responses into a ``PollInput``, in memory only.

    Responses are ordered by their random database id, which carries no
    arrival order and is the same on every run, so a re-run sees the same
    input (the pipeline then shuffles with a seed from the poll id). The ids
    the pipeline sees (``r01``…) are never mapped back or stored.
    """
    data_key = crypto.unwrap_key(master_key, poll.id, poll.wrapped_key)
    rows = session.execute(select(Response.id, Response.ciphertext, Response.nonce)
                           .where(Response.poll_id == poll.id)).all()
    rows = sorted(rows, key=lambda r: r.id.bytes)
    width = max(2, len(str(len(rows))))
    responses = [
        ResponseIn(id=f"r{i:0{width}d}",
                   text=crypto.decrypt_response(data_key, poll.id, row.id, row.ciphertext, row.nonce))
        for i, row in enumerate(rows, start=1)
    ]
    return PollInput(poll_id=str(poll.id), question=poll.question, sub_questions=poll.sub_questions or None,
                     n_invited=poll.n_invited or None, responses=responses)


def _record_common_ground(report: PipelineReport) -> None:
    """Say who shares each common-ground point, before its ids are stripped (§8.4 item 4)."""
    for sub in report.sub_issues:
        stance_of = {rid: theme.stance_id for theme in sub.themes for rid in theme.response_ids}
        group_of = {theme.stance_id: theme.group for theme in sub.themes}
        order = [theme.stance_id for theme in sub.themes]
        for point in sub.common_ground:
            stances = {stance_of[rid] for rid in point.response_ids if rid in stance_of}
            groups = {group_of[s] for s in stances} - {None}
            point.n_respondents = len(set(point.response_ids))
            point.stance_ids = [s for s in order if s in stances]
            point.groups = [g for g in GROUP_TYPES if g in groups]


def clean_report(report: PipelineReport, run_index: int) -> dict[str, Any]:
    """The report as stored: every per-response field removed (app spec §7.4).

    The result still validates as a ``schema.report.Report``; the stripped
    fields are back at their empty defaults.
    """
    report = report.model_copy(deep=True)
    _record_common_ground(report)
    report.meta.run_index = run_index
    data = report.model_dump(mode="json")
    for key in META_INTERNAL:
        data["meta"].pop(key, None)
    for sub in data["sub_issues"]:
        for key in SUB_ISSUE_INTERNAL:
            sub.pop(key, None)
        for theme in sub["themes"]:
            theme.pop("response_ids", None)
        for point in sub["common_ground"]:
            point.pop("response_ids", None)
    return data


# ---------------------------------------------------------------------------
# Running a job
# ---------------------------------------------------------------------------


def _set_stage(sessions: sessionmaker[Session], job_id: uuid.UUID, stage: str) -> None:
    with sessions() as session:
        session.execute(update(Job).where(Job.id == job_id).values(stage=stage))
        session.commit()


def _fail(session: Session, job: Job, error: str, now: datetime | None = None) -> None:
    """Mark a job failed, in the current transaction. ``error`` is a type name only."""
    job.status, job.stage, job.error = "failed", None, error[:JOB_ERROR_LEN]
    job.finished_at = now or _now()
    poll = session.get(Poll, job.poll_id, with_for_update=True)
    if poll is not None and poll.status == "analysing":
        # A failed re-run leaves the earlier report standing.
        poll.status = "analysed" if _report_count(session, poll.id) else "failed"
    session.add(PollEvent(poll_id=job.poll_id, event="analyse_failed", detail=job.error))


def run_job(sessions: sessionmaker[Session], settings: AppSettings, job_id: uuid.UUID, client: LLMClient,
            *, now: Callable[[], datetime] = _now) -> str:
    """Run a claimed job end to end. Returns the job's final status.

    No transaction is held open while the pipeline runs (up to about a minute).
    """
    if client.cache_dir is not None:
        raise AnalyseError("the LLM cache must be off when analysing real polls (it stores response text)")
    try:
        with sessions() as session:
            job = session.get(Job, job_id)
            if job is None or job.status != "running":
                raise AnalyseError("the job is not running")
            poll = session.get(Poll, job.poll_id)
            poll_input = build_poll_input(session, settings.master_key, poll)
        _set_stage(sessions, job_id, STAGE_ANALYSING)
        report = run_analysis(poll_input, settings.config, client).report  # the trace is dropped here
        del poll_input
        _set_stage(sessions, job_id, STAGE_STORING)

        with sessions() as session:
            job = session.get(Job, job_id, with_for_update=True)
            poll = session.get(Poll, job.poll_id, with_for_update=True)
            run_index = _report_count(session, poll.id) + 1
            session.add(Report(poll_id=poll.id, run_index=run_index, report_json=clean_report(report, run_index),
                               rerun_reason=job.rerun_reason))
            job.status, job.stage, job.finished_at = "done", None, now()
            poll.status = "analysed"
            session.add(PollEvent(poll_id=poll.id, event="analysed", detail=f"run {run_index}"))
            session.commit()
        log.info("job %s done", job_id)
        return "done"
    except Exception as e:  # noqa: BLE001 - any failure is recorded; its message is never kept
        error = type(e).__name__
        log.warning("job %s failed: %s", job_id, error)
        with sessions() as session:
            job = session.get(Job, job_id, with_for_update=True)
            if job is not None and job.status == "running":
                _fail(session, job, error, now())
                session.commit()
        return "failed"
