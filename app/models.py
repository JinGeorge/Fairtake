"""Database tables (app spec §5). Postgres only (app spec §10).

Anonymity rules (app spec §3), checked by tests/app/test_schema.py:
- ``invites`` and ``responses`` share no foreign key, id or value; the only
  column they have in common is ``poll_id``. Used invites are deleted, not
  marked (see ``Invite``).
- Neither table has a timestamp; invites have no "used at".
- Response ids are random UUIDs (version 4), never sequence numbers.
- Every token column holds a SHA-256 hash (``app.tokens.hash_token``), never
  the token itself.
- Response text is stored only as AES-GCM ciphertext (``app.crypto``).
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, validates

POLL_STATUSES = ("draft", "open", "closed", "analysing", "analysed", "failed")
MEMBER_STATUSES = ("waiting", "queued", "sent", "failed")
JOB_STATUSES = ("queued", "running", "done", "failed")
HASH_LEN = 64  # hex SHA-256
JOB_ERROR_LEN = 64  # an error type only, never text from a response

NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _today() -> date:
    return datetime.now(UTC).date()


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


class Organiser(Base):
    __tablename__ = "organisers"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    created_on: Mapped[date] = mapped_column(Date, default=_today)
    # Set only for a visitor's workspace in the public demo: when it is deleted (app.demo).
    demo_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    @validates("email")
    def _lower(self, _key: str, value: str) -> str:
        return value.strip().lower()


class LoginToken(Base):
    __tablename__ = "login_tokens"

    token_hash: Mapped[str] = mapped_column(String(HASH_LEN), primary_key=True)
    organiser_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organisers.id", ondelete="CASCADE"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used: Mapped[bool] = mapped_column(Boolean, default=False)


class OrganiserSession(Base):
    __tablename__ = "sessions"

    id_hash: Mapped[str] = mapped_column(String(HASH_LEN), primary_key=True)
    organiser_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organisers.id", ondelete="CASCADE"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Poll(Base):
    __tablename__ = "polls"
    __table_args__ = (CheckConstraint(_in("status", POLL_STATUSES), name="status"),
                      CheckConstraint("n_invited >= 0", name="n_invited"))

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    question: Mapped[str] = mapped_column(Text)
    sub_questions: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="draft")
    closes_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    n_invited: Mapped[int] = mapped_column(Integer, default=0)
    # The data key wrapped under the master key; NULL once shredded (app spec §4).
    wrapped_key: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organisers.id"), index=True)
    # 0, 1, 2… over the organiser's polls, in the order they were made. Picks the colour (app.artwork).
    number: Mapped[int] = mapped_column(Integer, default=0)
    # Set only for a poll anyone with the link can answer: how many responses it takes. ``n_invited`` is then 0.
    max_responses: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The links the organiser hands out, encrypted, so they can be shown again. NULL once closed.
    links_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    links_nonce: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    # Set for a poll with an email list or one anyone can answer (app.members).
    group_token_hash: Mapped[str | None] = mapped_column(String(HASH_LEN), nullable=True, unique=True)
    emailed_all: Mapped[bool] = mapped_column(Boolean, default=False)
    # The sample (app/demo_data) this demo poll was copied from: its answers are made up and may be shown.
    demo_sample: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_on: Mapped[date] = mapped_column(Date, default=_today)


class Invite(Base):
    """An unused member link. No timestamps and no reference to any response.

    A link's row is deleted when it is used, in the same transaction that
    inserts the response (``app.responses``). Marking it used instead would
    leave both rows with the same Postgres ``xmin``, which joins them.
    """

    __tablename__ = "invites"

    token_hash: Mapped[str] = mapped_column(String(HASH_LEN), primary_key=True)
    poll_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("polls.id", ondelete="CASCADE"), index=True)


class PollMember(Base):
    """One address on a poll's email list, with its member link, encrypted (``app.members``).

    In a poll anyone can answer, a row is added when an address first asks for a link.

    ``status`` is about the email only: waiting (not asked for yet), queued,
    sent or failed. Nothing here says whether the member has answered. Every
    row is deleted when the poll closes.
    """

    __tablename__ = "poll_members"
    __table_args__ = (CheckConstraint(_in("status", MEMBER_STATUSES), name="status"),
                      UniqueConstraint("poll_id", "address_hash"))

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    poll_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("polls.id", ondelete="CASCADE"))
    address_hash: Mapped[str] = mapped_column(String(HASH_LEN))  # keyed (app.crypto.address_hash)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    nonce: Mapped[bytes] = mapped_column(LargeBinary)
    status: Mapped[str] = mapped_column(String(16), default="waiting")
    resend: Mapped[bool] = mapped_column(Boolean, default=False)  # sent before, and asked for again
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_try_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Response(Base):
    """One encrypted response. No timestamps and no reference to any invite."""

    __tablename__ = "responses"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    poll_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("polls.id", ondelete="CASCADE"), index=True)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    nonce: Mapped[bytes] = mapped_column(LargeBinary)


class Report(Base):
    """A cleaned report (app spec §7.4); never holds response text or ids."""

    __tablename__ = "reports"

    poll_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("polls.id", ondelete="CASCADE"), primary_key=True)
    run_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    report_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    rerun_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class ShareLink(Base):
    __tablename__ = "share_links"

    token_hash: Mapped[str] = mapped_column(String(HASH_LEN), primary_key=True)
    poll_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("polls.id", ondelete="CASCADE"), index=True)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)


class Job(Base):
    """An Analyse run (app spec §7). ``error`` holds an error type only.

    At most one job per poll is queued or running at a time (a partial unique
    index), so two Analyse clicks can't start two runs.
    """

    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint(_in("status", JOB_STATUSES), name="status"),
        Index("uq_jobs_active_poll", "poll_id", unique=True,
              postgresql_where=text("status IN ('queued', 'running')")),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    poll_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("polls.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="queued")
    stage: Mapped[str | None] = mapped_column(String(32), nullable=True)
    rerun_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(String(JOB_ERROR_LEN), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DemoUsage(Base):
    """Analyses started in the public demo on one UTC day. Kept apart, so deleting a workspace can't lower it."""

    __tablename__ = "demo_usage"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    analyses: Mapped[int] = mapped_column(Integer, default=0)


class PollEvent(Base):
    """Audit log: created, opened, closed, analysed, re-run, shredded. Never response content."""

    __tablename__ = "poll_events"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    poll_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("polls.id", ondelete="CASCADE"), index=True)
    event: Mapped[str] = mapped_column(String(32))
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
