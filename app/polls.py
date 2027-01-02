"""Poll lifecycle: create, publish, close (app spec §2, §6).

Route handlers and the CLI call these; they hold no logic of their own
(app spec §10, migration-ready rules).

Closing a poll does two things for anonymity (app spec §3):
- deletes its unused invites, so no link works any more, its email list, and
  the stored copy of its links;
- rewrites all its responses in one transaction, in random order, so they
  share one Postgres ``xmin`` and arrival order can't be read through SQL.
"""

from __future__ import annotations

import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.orm import Session

from app import crypto
from app.models import Invite, Organiser, Poll, PollEvent, PollMember, Response
from app.tokens import hash_token, new_token
from pipeline.config import AppConfig


class PollError(ValueError):
    """The request can't be done; the message is safe to show the organiser."""


class OrganiserGone(PollError):
    """The organiser row was pruned (``app.auth.prune_organisers``) after they signed out."""


@dataclass(frozen=True)
class CreatedPoll:
    poll_id: uuid.UUID
    tokens: list[str]  # plain member tokens


def _now() -> datetime:
    return datetime.now(UTC)


def member_link(base_url: str, token: str) -> str:
    return f"{base_url.rstrip('/')}/r/{token}"


def _clean_text(value: str, what: str, max_chars: int) -> str:
    value = " ".join(value.split())
    if not value:
        raise PollError(f"{what} is empty")
    if len(value) > max_chars:
        raise PollError(f"{what} is longer than {max_chars} characters")
    return value


MAX_EMAIL_CHARS = 320
# One plain address: no commas, angle brackets, quotes or display names, so a
# sign-in email can only ever go to the one address that was typed.
_EMAIL_RE = re.compile(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+")


def normalise_email(value: str) -> str | None:
    """The address lowercased, or ``None`` if it isn't one plain email address."""
    email = value.strip().lower()
    if len(email) > MAX_EMAIL_CHARS or not _EMAIL_RE.fullmatch(email):
        return None
    return email


def hold_organiser(session: Session, organiser_id: uuid.UUID) -> bool:
    """Keep the organiser row from being pruned until this transaction ends. ``False`` if it is already gone.

    Take this before touching the organiser's other rows: ``app.auth.prune_organisers``
    locks in the same order, so the two can't deadlock.
    """
    stmt = select(Organiser.id).where(Organiser.id == organiser_id).with_for_update(read=True, key_share=True)
    return session.scalar(stmt) is not None


def get_or_create_organiser(session: Session, email: str) -> Organiser:
    """The organiser for this address, held (``hold_organiser``) until the transaction ends."""
    email = normalise_email(email)
    if email is None:
        raise PollError("that is not an email address")
    organiser = session.scalars(select(Organiser).where(Organiser.email == email)
                                .with_for_update(read=True, key_share=True)).one_or_none()
    if organiser is None:
        organiser = Organiser(email=email)
        session.add(organiser)
        session.flush()
    return organiser


def create_poll(session: Session, master_key: bytes, cfg: AppConfig, *, owner_id: uuid.UUID,
                question: str, n_links: int | None = None, sub_questions: list[str] | None = None,
                closes_at: datetime | None = None, publish: bool = True,
                addresses: list[str] | None = None, email_now: bool = False, anyone: bool = False,
                now: datetime | None = None) -> CreatedPoll:
    """Create a poll with its data key and its member links. Commits.

    Give one of:
    - ``n_links``, for links the organiser hands out;
    - ``addresses`` (from ``app.members.parse_addresses``), for one link per
      address and a group link; ``email_now`` then queues an email to each;
    - ``anyone=True``, for one shared link that gives any address its own link
      (``app.members.request_link``), up to ``max_open_poll_responses`` responses.
    """
    now = now or _now()
    if addresses is not None:
        n_links = len(addresses)
    if anyone:
        n_links = 0
    if n_links is None:
        raise PollError("enter the number of member links you need")
    question = _clean_text(question, "The question", cfg.max_question_chars)
    subs = [_clean_text(s, "A sub-question", cfg.max_question_chars) for s in (sub_questions or [])]
    if len(subs) > cfg.max_sub_questions:
        raise PollError(f"at most {cfg.max_sub_questions} sub-questions")
    needed = "email addresses" if addresses is not None else "member links"
    if not anyone and n_links < cfg.min_links_per_poll:
        raise PollError(f"it needs at least {cfg.min_links_per_poll} {needed}, because in a smaller group "
                        "the counts could show who said what")
    if n_links > cfg.max_links_per_poll:
        raise PollError(f"it can have at most {cfg.max_links_per_poll} {needed}")
    if closes_at is not None:
        if closes_at.tzinfo is None:
            raise PollError("the closing time needs a time zone")
        if closes_at <= now:
            raise PollError("the closing time is in the past")

    if not hold_organiser(session, owner_id):
        raise OrganiserGone("sign in again")
    if addresses is not None:
        used = session.scalar(select(func.coalesce(func.sum(Poll.n_invited), 0)).where(
            Poll.owner_id == owner_id, Poll.group_token_hash.is_not(None), Poll.created_on == now.date()))
        if used + n_links > cfg.member_emails_per_day:
            raise PollError(f"you can add at most {cfg.member_emails_per_day} email addresses a day")
    last = session.scalar(select(func.max(Poll.number)).where(Poll.owner_id == owner_id))
    poll_id = uuid.uuid4()
    data_key, wrapped = crypto.new_poll_key(master_key, poll_id)
    tokens = [new_token() for _ in range(n_links)]
    shared = anyone or addresses is not None
    links_ciphertext, links_nonce = (None, None) if shared else crypto.encrypt_links(
        data_key, poll_id, "\n".join(tokens))
    session.add(Poll(id=poll_id, question=question, sub_questions=subs or None, status="draft",
                     closes_at=closes_at, n_invited=n_links, wrapped_key=wrapped, owner_id=owner_id,
                     number=0 if last is None else last + 1,
                     created_on=now.date(), emailed_all=addresses is not None and email_now,
                     max_responses=cfg.max_open_poll_responses if anyone else None,
                     links_ciphertext=links_ciphertext, links_nonce=links_nonce,
                     group_token_hash=hash_token(crypto.group_token(data_key, poll_id)) if shared else None))
    session.flush()
    if tokens:
        session.execute(insert(Invite), [{"poll_id": poll_id, "token_hash": hash_token(t)} for t in tokens])
    if addresses is not None:
        session.execute(insert(PollMember), [
            member_row(data_key, poll_id, address, token, "queued" if email_now else "waiting")
            for address, token in zip(addresses, tokens, strict=True)])
    session.add(PollEvent(poll_id=poll_id, event="created", detail="open link" if anyone else f"{n_links} links"))
    if publish:
        _open(session, poll_id)
    session.commit()
    return CreatedPoll(poll_id=poll_id, tokens=tokens)


def member_row(data_key: bytes, poll_id: uuid.UUID, address: str, token: str, status: str) -> dict:
    member_id = uuid.uuid4()
    ciphertext, nonce = crypto.encrypt_member(data_key, poll_id, member_id, f"{address}\n{token}")
    return {"id": member_id, "poll_id": poll_id, "address_hash": crypto.address_hash(data_key, poll_id, address),
            "ciphertext": ciphertext, "nonce": nonce, "status": status}


def member_tokens(master_key: bytes, poll: Poll) -> list[str]:
    """Every link the organiser hands out, while the poll can still be answered; else empty.

    Used links are in the list too, and nothing says which: the organiser
    knows who has each link, so that would show who has answered.
    """
    if poll.links_ciphertext is None or poll.status not in ("draft", "open"):
        return []
    data_key = crypto.unwrap_key(master_key, poll.id, poll.wrapped_key)
    return crypto.decrypt_links(data_key, poll.id, poll.links_ciphertext, poll.links_nonce).split("\n")


def _open(session: Session, poll_id: uuid.UUID) -> None:
    session.execute(update(Poll).where(Poll.id == poll_id).values(status="open"))
    session.add(PollEvent(poll_id=poll_id, event="opened"))


def _lock(session: Session, poll_id: uuid.UUID) -> Poll:
    poll = session.scalars(select(Poll).where(Poll.id == poll_id).with_for_update()).one_or_none()
    if poll is None:
        raise PollError("no such poll")
    return poll


def publish_poll(session: Session, poll_id: uuid.UUID) -> None:
    """Draft → open: the member links start working. Commits."""
    poll = _lock(session, poll_id)
    if poll.status != "draft":
        raise PollError(f"the poll is {poll.status}, not a draft")
    _open(session, poll_id)
    session.commit()


def close_poll(session: Session, poll_id: uuid.UUID, *, automatic: bool = False) -> int:
    """Open → closed. Returns the number of responses. Commits.

    The poll row is locked first: a submit holds a lock on it until it
    commits, so no response can arrive after the rewrite below.
    """
    poll = _lock(session, poll_id)
    if poll.status != "open":
        raise PollError(f"the poll is {poll.status}, not open")
    session.execute(delete(Invite).where(Invite.poll_id == poll_id))
    session.execute(delete(PollMember).where(PollMember.poll_id == poll_id))
    poll.links_ciphertext = poll.links_nonce = None
    n = _rewrite_responses(session, poll_id)
    poll.status = "closed"
    session.add(PollEvent(poll_id=poll_id, event="closed", detail="automatic" if automatic else "manual"))
    session.commit()
    return n


def _rewrite_responses(session: Session, poll_id: uuid.UUID) -> int:
    """Delete and re-insert the poll's responses, shuffled, in the current transaction.

    Ids, ciphertexts and nonces are unchanged (ciphertexts are bound to the
    poll and response ids, not to row position), so nothing needs decrypting.
    """
    rows = [dict(r._mapping) for r in session.execute(
        select(Response.id, Response.poll_id, Response.ciphertext, Response.nonce)
        .where(Response.poll_id == poll_id))]
    if not rows:
        return 0
    secrets.SystemRandom().shuffle(rows)
    session.execute(delete(Response).where(Response.poll_id == poll_id))
    session.execute(insert(Response), rows)
    return len(rows)


def close_expired_polls(session: Session, now: datetime | None = None) -> list[uuid.UUID]:
    """Close every open poll whose closing time has passed. Commits each."""
    now = now or _now()
    due = session.scalars(select(Poll.id).where(Poll.status == "open", Poll.closes_at <= now)).all()
    session.rollback()
    closed = []
    for poll_id in due:
        try:
            close_poll(session, poll_id, automatic=True)
        except PollError:  # closed by someone else meanwhile
            session.rollback()
            continue
        closed.append(poll_id)
    return closed


def response_count(session: Session, poll_id: uuid.UUID) -> int:
    """The only thing an organiser learns about responses (app spec §3.5)."""
    return session.scalar(select(func.count()).select_from(Response).where(Response.poll_id == poll_id)) or 0


def responses_so_far(session: Session, poll: Poll) -> int:
    return session.scalar(select(func.count()).select_from(Response).where(Response.poll_id == poll.id)) or 0


def is_full(session: Session, poll: Poll) -> bool:
    """A poll anyone can answer that has all the responses it takes."""
    return poll.max_responses is not None and responses_so_far(session, poll) >= poll.max_responses


def is_accepting(poll: Poll, now: datetime | None = None) -> bool:
    """Open, and the closing time (if any) has not passed."""
    now = now or _now()
    return poll.status == "open" and (poll.closes_at is None or poll.closes_at > now)
