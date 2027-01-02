"""View models for the organiser's pages (app spec §2, §10).

Templates only display these; every wording and "which buttons show" decision
is made here, in tested Python. They carry counts and states only: nothing
here reads response text, ids or ciphertext (app spec §3.5). The only query on
``responses`` is the count.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Job, Poll, Report, Response
from app.polls import response_count
from app.retention import shredded_on
from app.share import active_share_links, latest_report

STATUS_LABELS = {
    "draft": "Draft",
    "open": "Collecting responses",
    "closed": "Closed",
    "analysing": "Preparing report",
    "analysed": "Report ready",
    "failed": "Analysis failed",
}
TOO_FEW_LABEL = "Too few responses"  # analysed, but stopped by the size gate: the report is a count only
ANONYMITY_LINE = ("Responses are anonymous. You'll see how many arrive, then a summary report once they are "
                  "analysed, but never individual answers.")
STAGE_LABELS = {
    None: "Waiting for the analysis to start…",
    "decrypting": "Preparing the responses…",
    "analysing": "The AI is reading and labelling the responses…",
    "storing": "Saving the report…",
}


def format_time(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%d %b %Y, %H:%M UTC").lstrip("0")


def format_date(when: date) -> str:
    return when.strftime("%d %b %Y").lstrip("0")


def responses_line(n: int, n_invited: int) -> str:
    """"1 of 3 responses received" (the noun follows the total when there is one)."""
    total = n_invited or n
    noun = "response" if total == 1 else "responses"
    return f"{n} of {n_invited} {noun} received" if n_invited else f"{n} {noun} received"


def shredded_count_line(received: int, n_invited: int) -> str:
    """After a shred: "2 of 3 responses received, since deleted"."""
    return f"{responses_line(received, n_invited)}, since deleted"


def status_label(status: str, report_status: str | None) -> str:
    """``report_status`` is the latest report's own status, if there is a report."""
    if status == "analysed" and report_status == "too_few_responses":
        return TOO_FEW_LABEL
    return STATUS_LABELS[status]


def percent_received(n: int, n_invited: int) -> int:
    """For the progress bar. Rounded, but never full or empty unless it really is."""
    if n_invited <= 0 or n <= 0:
        return 0
    return 100 if n >= n_invited else min(max(round(100 * n / n_invited), 1), 99)


class PollRow(BaseModel):
    id: uuid.UUID
    number: int
    question: str
    status_label: str
    responses_line: str
    closes_line: str | None
    created_on: str
    report_ready: bool  # the tile leads to the report instead of the poll page
    place: str = "current"  # where it goes on My polls: "featured", "current" or "earlier"


class PollPage(BaseModel):
    id: uuid.UUID
    number: int
    question: str
    sub_questions: list[str]
    status: str
    status_label: str
    responses_line: str
    received_percent: int | None  # for the progress bar; None when there is nothing to show
    closes_line: str | None
    can_publish: bool
    can_close: bool
    can_analyse: bool
    can_rerun: bool
    analysing_line: str | None  # progress while a run is queued or running
    failed_line: str | None
    has_report: bool
    run_line: str | None
    share_links_line: str
    can_revoke_share_links: bool
    can_shred: bool
    retention_line: str | None
    anonymity_line: str | None  # until there is a report
    all_links_used_line: str | None  # open, but every link is used or the poll is full
    too_few_line: str | None  # before Analyse, below the pipeline's size gate


def all_links_used_line(status: str, n: int, n_invited: int, max_responses: int | None = None) -> str | None:
    if status == "open" and max_responses is not None and n >= max_responses:
        return f"This poll has all {max_responses} responses it can take. Close it to analyse them."
    if status != "open" or n_invited == 0 or n < n_invited:
        return None
    return "Every member link has been used, so no more responses can arrive. Close the poll to analyse them."


def too_few_line(n: int, min_respondents: int) -> str | None:
    """The size-gate warning (pipeline §4.1): below it the report shows the count only."""
    if n >= min_respondents:
        return None
    if n == 0:
        return "No responses arrived, so there's nothing to analyse."
    noun = "response" if n == 1 else "responses"
    return (f"Only {n} {noun}. With fewer than {min_respondents}, the counts alone could show who said what, "
            "so the report will show the number of responses only, with no views.")


def my_polls(session: Session, organiser_id: uuid.UUID) -> list[PollRow]:
    counts = dict(session.execute(
        select(Response.poll_id, func.count()).join(Poll, Poll.id == Response.poll_id)
        .where(Poll.owner_id == organiser_id).group_by(Response.poll_id)).all())
    polls = session.scalars(select(Poll).where(Poll.owner_id == organiser_id)
                            .order_by(Poll.number.desc())).all()
    # Later runs overwrite earlier ones, leaving each poll's latest report.
    reports = {poll_id: tuple(rest) for poll_id, *rest in session.execute(
        select(Report.poll_id, Report.report_json["status"].astext, Report.report_json["n_received"].as_integer(),
               Report.created_at)
        .join(Poll, Poll.id == Report.poll_id).where(Poll.owner_id == organiser_id).order_by(Report.run_index))}

    full = [p.id for p in polls if p.status == "analysed" and p.id in reports
            and status_label(p.status, reports[p.id][0]) != TOO_FEW_LABEL]
    newest = max(full, key=lambda poll_id: reports[poll_id][2], default=None)

    def place(p: Poll) -> str:
        """The newest full report is featured. Polls with nothing left to do are "earlier"."""
        if p.id == newest:
            return "featured"
        nothing_to_do = p.status == "analysed" or (p.status == "closed" and not counts.get(p.id, 0))
        return "earlier" if nothing_to_do else "current"

    def row(p: Poll) -> PollRow:
        report_status, received, _ = reports.get(p.id, (None, None, None))
        line = responses_line(counts.get(p.id, 0), p.n_invited)
        if p.wrapped_key is None:  # shredded: the rows are gone, the report still knows the count
            line = responses_line(received, p.n_invited) if received is not None else "Responses deleted"
        return PollRow(id=p.id, number=p.number, question=p.question, status_label=status_label(p.status, report_status),
                       responses_line=line, closes_line=closes_line(p), created_on=format_date(p.created_on),
                       report_ready=p.status == "analysed", place=place(p))

    return [row(p) for p in polls]


def closes_line(poll: Poll) -> str | None:
    if poll.closes_at is None or poll.status not in ("draft", "open"):
        return None
    return f"Closes automatically on {format_time(poll.closes_at)}."


def poll_page(session: Session, poll: Poll, retention_days: int, min_respondents: int,
              now: datetime | None = None) -> PollPage:
    now = now or datetime.now(UTC)
    n = response_count(session, poll.id)
    runs = session.scalars(select(Report.created_at).where(Report.poll_id == poll.id)
                           .order_by(Report.run_index)).all()
    job = session.scalars(select(Job).where(Job.poll_id == poll.id)
                          .order_by(Job.created_at.desc()).limit(1)).one_or_none()
    shredded = poll.wrapped_key is None
    links = active_share_links(session, poll.id)
    count_line = responses_line(n, poll.n_invited)
    report = latest_report(session, poll.id)
    report_status = report.report_json.get("status") if report is not None else None
    received = n
    if shredded:
        # The rows are gone; the report still records how many were received.
        received = report.report_json.get("n_received") if report is not None else None
        count_line = (shredded_count_line(received, poll.n_invited) if received is not None
                      else "The responses have been deleted")

    failed_line = None
    if poll.status == "failed" or (job is not None and job.status == "failed" and poll.status != "analysing"):
        failed_line = (f"The last analysis didn't finish ({job.error or 'unknown error'}). "
                       + ("You can try again." if not runs else "The earlier report still stands."))

    if shredded:
        on = shredded_on(session, poll.id)
        retention_line = f"Responses deleted on {format_date(on)}." if on else "Responses deleted."
    elif runs:
        retention_line = (f"Responses will be deleted on {format_date((runs[0] + timedelta(days=retention_days)).date())}"
                          f", {retention_days} days after the first report.")
    else:
        retention_line = None

    used_up = all_links_used_line(poll.status, n, poll.n_invited, poll.max_responses)
    before_analyse = poll.status in ("closed", "failed") and not shredded and not runs
    few = too_few_line(n, min_respondents) if (used_up or before_analyse) else None

    return PollPage(
        id=poll.id,
        number=poll.number,
        question=poll.question,
        sub_questions=list(poll.sub_questions or []),
        status=poll.status,
        status_label=status_label(poll.status, report_status),
        responses_line=count_line,
        received_percent=(percent_received(received, poll.n_invited)
                          if poll.n_invited and received is not None else None),
        closes_line=closes_line(poll),
        can_publish=poll.status == "draft",
        can_close=poll.status == "open",
        can_analyse=poll.status in ("closed", "failed") and n > 0 and not shredded,
        can_rerun=poll.status == "analysed" and not shredded,
        analysing_line=STAGE_LABELS.get(job.stage if job else None) if poll.status == "analysing" else None,
        failed_line=failed_line,
        has_report=bool(runs),
        run_line=f"Analysis run {len(runs)}" if len(runs) > 1 else None,
        share_links_line=("No report link yet." if links == 0 else
                          "1 report link works." if links == 1 else f"{links} report links work."),
        can_revoke_share_links=links > 0,
        can_shred=bool(runs) and not shredded and poll.status != "analysing",
        retention_line=retention_line,
        anonymity_line=None if runs or shredded else ANONYMITY_LINE,
        all_links_used_line=used_up,
        too_few_line=few,
    )
