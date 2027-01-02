"""The public demo (app spec §14): a temporary workspace for each visitor, with sample polls.

On only when ``FAIRTAKE_DEMO`` is set. A visitor gets an organiser row with no
real address, a session, and two polls copied from ``app/demo_data``: one with
its report, one ready to analyse. The worker deletes the workspace, with
everything in it, when it expires.

The samples' answers are made up, so the demo may show them. They are read
from the sample file, never from the database: no page shows a stored
response, here or anywhere else (app spec §3.5).
"""

from __future__ import annotations

import functools
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app import crypto
from app.models import DemoUsage, Job, Organiser, OrganiserSession, Poll, PollEvent, Report, Response
from app.polls import PollError
from app.tokens import hash_token, new_token
from pipeline.config import DemoConfig

DATA_DIR = Path(__file__).parent / "demo_data"
SAMPLES = ("early_training", "pet_policy")  # in poll-number order: the finished one, then the one to analyse
ADDRESS_DOMAIN = "demo.invalid"  # reserved: can never receive email


class DemoFull(Exception):
    """There are as many workspaces as the demo allows."""


@dataclass(frozen=True)
class Sample:
    question: str
    sub_questions: list[str] | None
    responses: list[str]
    report: dict[str, Any] | None


@functools.cache
def load_sample(name: str) -> Sample:
    if name not in SAMPLES:
        raise KeyError(name)
    data = json.loads((DATA_DIR / f"{name}.json").read_text(encoding="utf-8"))
    return Sample(data["question"], data["sub_questions"], data["responses"], data["report"])


def _now() -> datetime:
    return datetime.now(UTC)


def start_workspace(session: Session, master_key: bytes, cfg: DemoConfig, now: datetime | None = None) -> str:
    """Make a workspace with the sample polls; return its plain session id. Commits."""
    now = now or _now()
    live = session.scalar(select(func.count()).select_from(Organiser).where(Organiser.demo_expires_at > now))
    if live >= cfg.max_workspaces:
        session.rollback()
        raise DemoFull
    expires = now + timedelta(hours=cfg.workspace_hours)
    organiser = Organiser(email=f"demo-{uuid.uuid4().hex}@{ADDRESS_DOMAIN}", demo_expires_at=expires)
    session.add(organiser)
    session.flush()
    for number, name in enumerate(SAMPLES):
        _add_sample(session, master_key, organiser.id, number, name, now)
    session_id = new_token()
    session.add(OrganiserSession(id_hash=hash_token(session_id), organiser_id=organiser.id, expires_at=expires))
    session.commit()
    return session_id


def _add_sample(session: Session, master_key: bytes, owner_id: uuid.UUID, number: int, name: str,
                now: datetime) -> None:
    """One closed poll with its answers encrypted as usual, and its report if the sample has one."""
    sample = load_sample(name)
    poll_id = uuid.uuid4()
    data_key, wrapped = crypto.new_poll_key(master_key, poll_id)
    session.add(Poll(id=poll_id, question=sample.question, sub_questions=sample.sub_questions, owner_id=owner_id,
                     status="analysed" if sample.report else "closed", n_invited=len(sample.responses),
                     wrapped_key=wrapped, number=number, created_on=now.date(), demo_sample=name))
    session.flush()
    rows = []
    for text in sample.responses:
        response_id = uuid.uuid4()
        ciphertext, nonce = crypto.encrypt_response(data_key, poll_id, response_id, text)
        rows.append({"id": response_id, "poll_id": poll_id, "ciphertext": ciphertext, "nonce": nonce})
    session.execute(insert(Response), rows)
    session.add(PollEvent(poll_id=poll_id, event="closed", detail="demo sample", created_at=now))
    if sample.report:
        session.add(Report(poll_id=poll_id, run_index=1, report_json=sample.report, created_at=now))


def check_new_poll(session: Session, organiser_id: uuid.UUID, cfg: DemoConfig, delivery: str) -> None:
    """Refuse a poll the demo doesn't allow."""
    if delivery != "links":
        raise PollError("the demo sends no emails, so choose to hand out the links yourself")
    n = session.scalar(select(func.count()).select_from(Poll).where(Poll.owner_id == organiser_id))
    if n >= cfg.max_polls:
        raise PollError(f"a demo workspace can have at most {cfg.max_polls} polls")


def count_analysis(session: Session, organiser_id: uuid.UUID, cfg: DemoConfig, now: datetime | None = None) -> None:
    """Count one analysis towards the demo's limits, or refuse it. The caller commits.

    The day's row stays locked until then, so two requests can't both take the last one.
    """
    day = (now or _now()).date()
    row = pg_insert(DemoUsage).values(day=day, analyses=1)
    used = session.scalar(row.on_conflict_do_update(
        index_elements=[DemoUsage.day], set_={"analyses": DemoUsage.analyses + 1}).returning(DemoUsage.analyses))
    if used > cfg.analyses_per_day:
        raise PollError("the demo has run all its analyses for today. The finished sample still shows a full report")
    mine = session.scalar(select(func.count()).select_from(Job).join(Poll, Poll.id == Job.poll_id)
                          .where(Poll.owner_id == organiser_id))
    if mine >= cfg.analyses_per_workspace:
        raise PollError(f"a demo workspace can run {cfg.analyses_per_workspace} analyses, and this one has used them")


def delete_expired_workspaces(session: Session, now: datetime | None = None) -> int:
    """Delete every expired workspace with its polls, answers and reports; return how many. Commits."""
    now = now or _now()
    # Locked first: a poll being created holds the row, and finds it gone afterwards (``hold_organiser``).
    ids = list(session.scalars(select(Organiser.id).where(Organiser.demo_expires_at <= now)
                               .with_for_update(skip_locked=True)))
    if ids:
        session.execute(delete(Poll).where(Poll.owner_id.in_(ids)).execution_options(synchronize_session=False))
        session.execute(delete(Organiser).where(Organiser.id.in_(ids)).execution_options(synchronize_session=False))
    session.commit()
    return len(ids)
