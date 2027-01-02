"""Organiser routes: sign-in, My polls, poll pages and actions (app spec §2, §9, §11 step 5).

Routes are thin: they check the session and ownership, call a service
(``auth``, ``polls``, ``analyse``, ``share``, ``retention``) and render a view
model from ``dashboard_view``. No route here reads response text: the only
thing an organiser learns about responses is their count (app spec §3.5).

Every route under ``/polls/{poll_id}`` goes through ``_owned``: a poll that
isn't the signed-in organiser's gets the same 404 as one that doesn't exist.
Every POST checks the CSRF double-submit cookie.
"""

from __future__ import annotations

import csv
import io
import uuid
from collections.abc import Callable
from datetime import datetime
from urllib.parse import quote

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session, sessionmaker

from app import auth, csrf
from app.analyse import request_analyse
from app.dashboard_view import PollPage, format_time, my_polls, poll_page
from app.demo import check_new_poll, count_analysis
from app.email import Mailer
from app.members import email_everyone, member_panel, parse_addresses, retry_failed
from app.models import Organiser, Poll
from app.polls import (
    OrganiserGone,
    PollError,
    close_poll,
    create_poll,
    member_link, member_tokens,
    normalise_email,
    publish_poll,
)
from app.ratelimit import RateLimiter
from app.report_view import details_view, load_report, simple_view
from app.retention import shred_poll
from app.settings import AppSettings
from app.share import create_share_link, latest_report, report_link, revoke_share_links

SIGNIN_SENT = ("If that address can sign in, we've sent a link. It works once, for {minutes} minutes. "
               "If nothing arrives, check your spam folder or try again.")


CANT_CREATE = "Can't create the poll: "


def utc_offsets() -> list[str]:
    """UTC offsets for the closing-time form: every half hour, plus the few quarter-hour zones."""
    minutes = sorted(set(range(-12 * 60, 14 * 60 + 1, 30)) | {345, 525, 765})
    return [f"{'+' if m >= 0 else '-'}{abs(m) // 60:02d}:{abs(m) % 60:02d}" for m in minutes]


OFFSETS = utc_offsets()


def parse_closes_at(local: str, offset: str) -> datetime | None:
    """``2026-12-20T18:00`` + ``+11:00`` → an aware datetime; empty → ``None``."""
    local = local.strip()
    if not local:
        return None
    if offset not in OFFSETS:
        raise PollError("choose the time zone of the closing time")
    try:
        return datetime.fromisoformat(f"{local}{offset}")
    except ValueError:
        raise PollError("the closing time isn't a valid date and time") from None


def start_step(error: str | None) -> int:
    """The step of the new-poll form that holds what the error is about: 1 is the question, 2 the rest."""
    about_question = ("the question ", "a sub-question ", "at most ")
    return 1 if error is None or error.removeprefix(CANT_CREATE).lower().startswith(about_question) else 2


def links_csv(links: list[str]) -> str:
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["link"])
    w.writerows([link] for link in links)
    return out.getvalue()


def add_organiser_routes(app: FastAPI, *, settings: AppSettings, sessions: sessionmaker[Session],
                         templates: Jinja2Templates, mailer: Mailer, secure: bool) -> None:
    cfg = settings.config.app
    if settings.demo:
        cfg = cfg.model_copy(update={"max_links_per_poll": min(cfg.max_links_per_poll, cfg.demo.max_links)})
    cookie = auth.cookie_name(secure)
    email_limiter = RateLimiter(cfg.signin_emails_per_hour, window_s=3600)

    # -- helpers ------------------------------------------------------------

    def page(request: Request, name: str, ctx: dict, status: int = 200) -> HTMLResponse:
        token = csrf.token_for(request.cookies, secure)
        response = templates.TemplateResponse(request, name, {
            **ctx, "csrf_field": csrf.FIELD, "csrf_token": token}, status_code=status)
        csrf.set_cookie(response, token, secure)
        return response

    def message(request: Request, title: str, body: str, status: int = 200, **extra) -> HTMLResponse:
        return page(request, "message.html", {"title": title, "body": body, **extra}, status)

    def bad_csrf(request: Request) -> HTMLResponse:
        return message(request, "Please try again",
                       "This form expired or was sent from somewhere else. Go back, reload the page and "
                       "try again.", 403)

    def not_found(request: Request, organiser: Organiser) -> HTMLResponse:
        return message(request, "Poll not found", "There's no poll here, or it isn't one of yours.", 404,
                       organiser=organiser)

    def to_signin() -> RedirectResponse:
        return RedirectResponse("/signin", status_code=303)

    def signed_in(db: Session, request: Request) -> Organiser | None:
        return auth.organiser_for(db, request.cookies.get(cookie))

    def _owned(db: Session, request: Request, poll_id: uuid.UUID
               ) -> tuple[Organiser | None, Poll | None, Response | None]:
        """(organiser, poll, None), or (…, …, the response to send instead)."""
        organiser = signed_in(db, request)
        if organiser is None:
            return None, None, to_signin()
        poll = auth.owned_poll(db, organiser.id, poll_id)
        if poll is None:
            return organiser, None, not_found(request, organiser)
        return organiser, poll, None

    def link_list(poll_id: uuid.UUID, tokens: list[str]) -> dict:
        """The links to hand out, for ``ui.member_links``. The page carries the CSV, so no route serves links."""
        links = [member_link(cfg.base_url, t) for t in tokens]
        return {"all": links, "csv_href": f"data:text/csv;charset=utf-8,{quote(links_csv(links))}",
                "csv_name": f"fairtake-links-{str(poll_id)[:8]}.csv"}

    def view_of(db: Session, organiser: Organiser, poll: Poll) -> PollPage:
        view = poll_page(db, poll, cfg.retention_days, settings.config.pipeline.min_respondents)
        if organiser.demo_expires_at is not None and poll.wrapped_key is not None:
            view.retention_line = f"This demo workspace is deleted on {format_time(organiser.demo_expires_at)}."
        return view

    def sample_url(poll: Poll) -> str | None:
        """Where a demo sample's made-up answers are shown. Nothing for any other poll."""
        return f"/polls/{poll.id}/sample" if settings.demo and poll.demo_sample else None

    def poll_view(request: Request, db: Session, organiser: Organiser, poll: Poll, *,
                  error: str | None = None, status: int = 200, **extra) -> HTMLResponse:
        view = view_of(db, organiser, poll)
        tokens = member_tokens(settings.master_key, poll)
        members = member_panel(db, settings.master_key, cfg.base_url, poll)
        return page(request, "poll.html", {
            "organiser": organiser, "view": view, "members": members, "sample_url": sample_url(poll),
            "links": link_list(poll.id, tokens) if tokens else None, "error": error, **extra}, status)

    def back_to(poll_id: uuid.UUID) -> RedirectResponse:
        return RedirectResponse(f"/polls/{poll_id}", status_code=303)

    def no_report(request: Request, organiser: Organiser, poll_id: uuid.UUID) -> HTMLResponse:
        return message(request, "No report yet", "Run Analyse once the poll has closed.", 404,
                       organiser=organiser, link=(f"/polls/{poll_id}", "Back to the poll"))

    # -- sign-in ------------------------------------------------------------

    @app.get("/signin", response_class=HTMLResponse)
    def signin_form(request: Request):
        if settings.demo:  # no accounts: the front page opens a workspace
            return RedirectResponse("/", status_code=303)
        with sessions() as db:
            if signed_in(db, request) is not None:
                return RedirectResponse("/polls", status_code=303)
        return page(request, "signin.html", {})

    @app.post("/signin", response_class=HTMLResponse)
    def signin_request(request: Request, email: str = Form(""), csrf_token: str = Form("")):
        if settings.demo:
            return RedirectResponse("/", status_code=303)
        if not csrf.is_valid(request.cookies, csrf_token, secure):
            return bad_csrf(request)
        address = normalise_email(email)
        # The reply is the same whether the address is new, known, malformed or rate-limited.
        if address is not None and email_limiter.allow(address):
            with sessions() as db:
                token = auth.request_sign_in(db, address, cfg)
            if token is not None:
                mailer(address, f"{cfg.base_url.rstrip('/')}/signin/{token}")
        return message(request, "Check your email", SIGNIN_SENT.format(minutes=cfg.login_token_minutes),
                       look="email")

    @app.get("/signin/{token}", response_class=HTMLResponse)
    def signin_confirm(request: Request, token: str):
        # Opening the link uses nothing up: email scanners open links on their own.
        return page(request, "signin_confirm.html", {"token": token})

    @app.post("/signin/{token}", response_class=HTMLResponse)
    def signin_finish(request: Request, token: str, csrf_token: str = Form("")):
        if not csrf.is_valid(request.cookies, csrf_token, secure):
            return bad_csrf(request)
        with sessions() as db:
            session_id = auth.sign_in(db, token, cfg)
        if session_id is None:
            return message(request, "This sign-in link has expired or was already used",
                           "Each link works once, for a short time. Ask for a new one.", 400,
                           link=("/signin", "Get a new sign-in link"))
        response = RedirectResponse("/polls", status_code=303)
        response.set_cookie(cookie, session_id, max_age=cfg.session_days * 86400, httponly=True,
                            samesite="lax", secure=secure, path="/")
        return response

    @app.post("/signout", response_class=HTMLResponse)
    def signout(request: Request, csrf_token: str = Form(""), everywhere: str = Form("")):
        if not csrf.is_valid(request.cookies, csrf_token, secure):
            return bad_csrf(request)
        with sessions() as db:
            organiser = signed_in(db, request)
            if organiser is not None and everywhere:
                auth.sign_out_everywhere(db, organiser.id)
            else:
                auth.sign_out(db, request.cookies.get(cookie))
        response = message(request, "You're signed out",
                           "You've been signed out on every device, and any unused sign-in links no longer work." if everywhere else "You've been signed out.",
                           link=("/signin", "Sign in again"))
        response.delete_cookie(cookie, path="/", secure=secure, httponly=True, samesite="lax")
        return response

    # -- My polls and new polls --------------------------------------------

    @app.get("/polls", response_class=HTMLResponse)
    def polls_list(request: Request):
        with sessions() as db:
            organiser = signed_in(db, request)
            if organiser is None:
                return to_signin()
            rows = my_polls(db, organiser.id)
        return page(request, "my_polls.html", {"organiser": organiser, "polls": rows, "nav": "polls"})

    def new_form(request: Request, organiser: Organiser, *, values: dict | None = None,
                 error: str | None = None, status: int = 200) -> HTMLResponse:
        return page(request, "poll_new.html", {
            "organiser": organiser, "values": values or {}, "error": error, "offsets": OFFSETS,
            "min_links": cfg.min_links_per_poll, "max_links": cfg.max_links_per_poll, "max_subs": cfg.max_sub_questions,
            "max_question": cfg.max_question_chars, "max_open": cfg.max_open_poll_responses,
            "delivery": "links" if settings.demo else (values or {}).get("delivery", "email"), "email_now": (values or {}).get("email_now", True),
            "min_respondents": settings.config.pipeline.min_respondents, "start_step": start_step(error)}, status)

    @app.get("/polls/new", response_class=HTMLResponse)
    def poll_new(request: Request):
        with sessions() as db:
            organiser = signed_in(db, request)
        if organiser is None:
            return to_signin()
        return new_form(request, organiser)

    @app.post("/polls/new")
    def poll_create(request: Request, question: str = Form(""), sub_questions: str = Form(""),
                    links: str = Form(""), closes_at: str = Form(""), tz: str = Form("+00:00"),
                    delivery: str = Form("links"), addresses: str = Form(""), email_now: str = Form(""),
                    csrf_token: str = Form("")):
        if not csrf.is_valid(request.cookies, csrf_token, secure):
            return bad_csrf(request)
        values = {"question": question, "sub_questions": sub_questions, "links": links,
                  "closes_at": closes_at, "tz": tz, "delivery": delivery, "addresses": addresses,
                  "email_now": bool(email_now)}
        by_email, anyone = delivery == "email", delivery == "anyone"
        with sessions() as db:
            organiser = signed_in(db, request)
            if organiser is None:
                return to_signin()
            try:
                if settings.demo:
                    check_new_poll(db, organiser.id, cfg.demo, delivery)
                if by_email:
                    n_links, listed = None, parse_addresses(addresses)
                elif anyone:
                    n_links, listed = None, None
                else:
                    listed = None
                    try:
                        n_links = int(links)
                    except ValueError:
                        raise PollError("enter the number of member links you need") from None
                subs = [line for line in sub_questions.splitlines() if line.strip()]
                created = create_poll(db, settings.master_key, cfg, owner_id=organiser.id, question=question,
                                      sub_questions=subs, n_links=n_links,
                                      closes_at=parse_closes_at(closes_at, tz), addresses=listed,
                                      email_now=bool(email_now), anyone=anyone)
            except OrganiserGone:  # signed out and pruned while this request ran
                db.rollback()
                return RedirectResponse("/signin", status_code=303)
            except PollError as e:
                db.rollback()
                return new_form(request, organiser, values=values, error=f"{CANT_CREATE}{e}.",
                                status=422)
            poll = db.get(Poll, created.poll_id)
            question_text, number = poll.question, poll.number
        if by_email or anyone:  # the links go out by email; the poll page shows the link to share
            return back_to(created.poll_id)
        return page(request, "poll_links.html", {
            "organiser": organiser, "poll_id": created.poll_id, "number": number, "question": question_text,
            "links": link_list(created.poll_id, created.tokens)})

    # -- one poll -----------------------------------------------------------

    @app.get("/polls/{poll_id}", response_class=HTMLResponse)
    def poll_show(request: Request, poll_id: uuid.UUID):
        with sessions() as db:
            organiser, poll, early = _owned(db, request, poll_id)
            if early is not None:
                return early
            return poll_view(request, db, organiser, poll)

    def action(request: Request, poll_id: uuid.UUID, csrf_token: str, do: Callable[[Session], dict | None]
               ) -> Response:
        """Run one poll action for its owner, then go back to the poll page.

        ``do`` returns ``None`` (redirect) or extra values to show on the poll
        page right away (a new report link, shown once). A refusal shows the
        poll page with the reason.
        """
        if not csrf.is_valid(request.cookies, csrf_token, secure):
            return bad_csrf(request)
        with sessions() as db:
            organiser, poll, early = _owned(db, request, poll_id)
            if early is not None:
                return early
            try:
                extra = do(db)
            except PollError as e:
                db.rollback()
                error, status, extra = f"Can't do that: {e}.", 409, {}
            else:
                if extra is None:
                    return back_to(poll_id)
                error, status = None, 200
            db.expire_all()
            return poll_view(request, db, organiser, db.get(Poll, poll_id), error=error, status=status, **extra)

    @app.post("/polls/{poll_id}/publish")
    def poll_publish(request: Request, poll_id: uuid.UUID, csrf_token: str = Form("")):
        def do(db):
            publish_poll(db, poll_id)
        return action(request, poll_id, csrf_token, do)

    @app.post("/polls/{poll_id}/members/email")
    def poll_email_everyone(request: Request, poll_id: uuid.UUID, csrf_token: str = Form("")):
        def do(db):
            email_everyone(db, db.get(Poll, poll_id))
        return action(request, poll_id, csrf_token, do)

    @app.post("/polls/{poll_id}/members/retry")
    def poll_retry_emails(request: Request, poll_id: uuid.UUID, csrf_token: str = Form("")):
        def do(db):
            retry_failed(db, db.get(Poll, poll_id))
        return action(request, poll_id, csrf_token, do)

    @app.post("/polls/{poll_id}/close")
    def poll_close(request: Request, poll_id: uuid.UUID, csrf_token: str = Form("")):
        def do(db):
            close_poll(db, poll_id)
        return action(request, poll_id, csrf_token, do)

    @app.post("/polls/{poll_id}/analyse")
    def poll_analyse(request: Request, poll_id: uuid.UUID, rerun_reason: str = Form(""),
                     csrf_token: str = Form("")):
        def do(db):
            if settings.demo:
                count_analysis(db, db.get(Poll, poll_id).owner_id, cfg.demo)
            request_analyse(db, poll_id, rerun_reason=rerun_reason or None)
        return action(request, poll_id, csrf_token, do)

    @app.post("/polls/{poll_id}/share", response_class=HTMLResponse)
    def poll_share(request: Request, poll_id: uuid.UUID, csrf_token: str = Form("")):
        return action(request, poll_id, csrf_token, lambda db: {
            "new_share_link": report_link(cfg.base_url, create_share_link(db, poll_id))})

    @app.post("/polls/{poll_id}/share/revoke")
    def poll_share_revoke(request: Request, poll_id: uuid.UUID, csrf_token: str = Form("")):
        def do(db):
            revoke_share_links(db, poll_id)
        return action(request, poll_id, csrf_token, do)

    @app.get("/polls/{poll_id}/delete", response_class=HTMLResponse)
    def poll_delete_confirm(request: Request, poll_id: uuid.UUID):
        with sessions() as db:
            organiser, poll, early = _owned(db, request, poll_id)
            if early is not None:
                return early
            view = view_of(db, organiser, poll)
        return page(request, "poll_delete.html", {"organiser": organiser, "view": view})

    @app.post("/polls/{poll_id}/delete")
    def poll_delete(request: Request, poll_id: uuid.UUID, confirm: str = Form(""), csrf_token: str = Form("")):
        def do(db):
            if confirm != "yes":
                raise PollError("tick the box to confirm that the responses will be deleted for good")
            shred_poll(db, poll_id, automatic=False)
        return action(request, poll_id, csrf_token, do)

    # -- the organiser's own view of the report (no report link needed) ----

    @app.get("/polls/{poll_id}/report", response_class=HTMLResponse)
    def poll_report(request: Request, poll_id: uuid.UUID):
        with sessions() as db:
            organiser, poll, early = _owned(db, request, poll_id)
            if early is not None:
                return early
            row = latest_report(db, poll_id)
            if row is None:
                return no_report(request, organiser, poll_id)
            view = simple_view(load_report(row.report_json), poll.question, poll.max_responses is not None)
        return page(request, "report.html", {
            "organiser": organiser, "view": view, "number": poll.number,
            "details_url": f"/polls/{poll_id}/report/details", "sample_url": sample_url(poll),
            "back_url": f"/polls/{poll_id}"})

    @app.get("/polls/{poll_id}/report/details", response_class=HTMLResponse)
    def poll_report_details(request: Request, poll_id: uuid.UUID):
        with sessions() as db:
            organiser, poll, early = _owned(db, request, poll_id)
            if early is not None:
                return early
            row = latest_report(db, poll_id)
            if row is None:
                return no_report(request, organiser, poll_id)
            view = details_view(load_report(row.report_json), poll.question, settings.config.pipeline,
                                row.rerun_reason, poll.max_responses is not None)
        return page(request, "report_details.html", {
            "organiser": organiser, "view": view, "number": poll.number, "report_url": f"/polls/{poll_id}/report",
            "back_url": f"/polls/{poll_id}"})
