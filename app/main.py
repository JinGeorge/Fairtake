"""FastAPI app: member response form, report pages and organiser pages (app spec §2, §8, §9, §10, §11).

Routes are thin: they call a service and render a template. The organiser's
routes live in ``app.organiser_web``. Run with ``python -m app.serve``
(redacted logging, no access log with IP addresses).
"""

from __future__ import annotations

import functools
import hashlib
import mimetypes
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session, sessionmaker
from starlette.exceptions import HTTPException

from app import csrf
from app.artwork import PAGE_LOOKS, poll_look
from app.db import make_engine, make_sessionmaker
from app.demo_web import add_demo_routes
from app.email import Mailer, make_mailer
from app.logs import access_log_middleware
from app.members import poll_for_group_link, request_link
from app.organiser_web import add_organiser_routes
from app.polls import is_accepting, is_full, normalise_email, responses_so_far
from app.ratelimit import RateLimiter, client_of
from app.report_view import details_view, load_report, simple_view
from app.responses import LinkState, Outcome, open_link, submit
from app.settings import AppSettings
from app.share import shared_report

HERE = Path(__file__).parent

# Static file types come from the OS; on Windows the registry can map .js to
# text/plain, which browsers then refuse to run under `nosniff`. Pin them.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("font/woff2", ".woff2")

CSP = ("default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; font-src 'self'; "
       "form-action 'self'; frame-ancestors 'none'; base-uri 'none'")

@functools.cache
def static_url(path: str) -> str:
    """``/static/<path>?v=<content hash>``, so a changed file is never served from a stale cache."""
    digest = hashlib.sha256((HERE / "static" / path).read_bytes()).hexdigest()[:10]
    return f"/static/{path}?v={digest}"


ERRORS = {
    Outcome.EMPTY: "Please write a response before sending.",
    Outcome.TOO_LONG: "Your response is longer than {max} characters. Please shorten it.",
}


def create_app(settings: AppSettings, sessions: sessionmaker[Session] | None = None,
               mailer: Mailer | None = None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    if sessions is None:
        sessions = make_sessionmaker(make_engine(settings.database_url))
    if mailer is None:
        mailer = make_mailer(settings)
    secure = settings.env == "prod"
    max_chars = settings.max_response_chars
    # Separate buckets: readers of a shared report (often many people behind one
    # building's IP) must not use up the limit for member links, or each other's.
    limiter = RateLimiter(settings.config.app.rate_limit_per_minute)
    report_limiter = RateLimiter(settings.config.app.report_rate_limit_per_minute)
    join_limiter = RateLimiter(settings.config.app.report_rate_limit_per_minute)  # a whole chat may tap it at once
    link_request_limiter = RateLimiter(settings.config.app.member_link_requests_per_hour, window_s=3600)
    # Link requests to an organiser's open polls, so a shared link can't send endless email.
    open_poll_limiter = RateLimiter(settings.config.app.member_emails_per_day, window_s=86400)
    signin_limiter = RateLimiter(settings.config.app.signin_rate_limit_per_minute)
    templates = Jinja2Templates(directory=HERE / "templates")  # autoescapes .html
    templates.env.globals["static_url"] = static_url
    templates.env.globals["poll_look"] = poll_look
    templates.env.globals["page_looks"] = PAGE_LOOKS
    templates.env.globals["demo"] = settings.demo  # shows the demo notice on every page

    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    @app.middleware("http")
    async def headers_and_limits(request: Request, call_next):
        path = request.url.path
        client = client_of(request, settings.client_ip_header)
        if path.startswith("/r/"):
            allowed = limiter.allow(client)
        elif path.startswith("/join/"):
            allowed = join_limiter.allow(client)
        elif path.startswith("/report/"):
            allowed = report_limiter.allow(client)
        elif path == "/signin" or path.startswith("/signin/"):
            # Counts GETs too: opening /signin/<token> pages is token probing.
            allowed = signin_limiter.allow(client)
        else:
            allowed = True
        if not allowed:
            response = templates.TemplateResponse(request, "message.html", {
                "title": "Too many requests",
                "body": "Please wait a minute and try again."}, status_code=429)
        else:
            response = await call_next(request)
        return with_headers(request, response)

    def with_headers(request: Request, response: Response) -> Response:
        response.headers["Content-Security-Policy"] = CSP
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        if not request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
        if secure:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    app.middleware("http")(access_log_middleware)

    @app.get("/healthz")
    def healthz():
        """Is the app up? Says nothing else. Any site may ask: the demo's front page waits for it (front_page/)."""
        return PlainTextResponse("ok", headers={"Access-Control-Allow-Origin": "*"})

    # -- pages for addresses that don't exist and for errors ------------------

    @app.exception_handler(HTTPException)
    def http_error(request: Request, exc: HTTPException) -> HTMLResponse:
        return templates.TemplateResponse(request, "message.html", {
            "title": "We can't find that page",
            "body": "The address may be mistyped or cut short. If someone sent you a link, check that you copied "
                    "all of it."}, status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(RequestValidationError)  # for example, a poll address that isn't an id
    def bad_request(request: Request, exc: RequestValidationError) -> HTMLResponse:
        return http_error(request, HTTPException(422))

    @app.exception_handler(Exception)
    def server_error(request: Request, exc: Exception) -> Response:
        # Runs outside the middleware above, so it adds the security headers itself.
        return with_headers(request, templates.TemplateResponse(request, "message.html", {
            "title": "Something went wrong",
            "body": "This is a problem on our side. Please wait a minute, then try again."}, status_code=500))

    def form_page(request: Request, token: str, view, *, text: str = "", error: str | None = None,
                  status: int = 200) -> HTMLResponse:
        csrf_token = csrf.token_for(request.cookies, secure)
        response = templates.TemplateResponse(request, "respond.html", {
            "view": view, "token": token, "text": text, "error": error, "max_chars": max_chars,
            "min_respondents": settings.config.pipeline.min_respondents,
            "csrf_field": csrf.FIELD, "csrf_token": csrf_token}, status_code=status)
        csrf.set_cookie(response, csrf_token, secure)
        return response

    def link_page(request: Request, state: LinkState) -> HTMLResponse:
        if state is LinkState.CLOSED:
            return templates.TemplateResponse(request, "message.html", {
                "title": "This poll has closed",
                "body": "It is no longer taking responses."}, status_code=410)
        if state is LinkState.FULL:
            return templates.TemplateResponse(request, "message.html", {
                "title": "This poll is full",
                "body": "It has all the responses it can take, so it can't accept any more."}, status_code=410)
        return templates.TemplateResponse(request, "message.html", {
            "title": "This link has already been used or isn't valid",
            "body": "Each link works once. If you haven't responded yet, check that you "
                    "copied the whole link, or ask the organiser for a new one."}, status_code=404)

    if settings.demo:  # before the usual front page, so its "/" is the one that answers
        add_demo_routes(app, settings=settings, sessions=sessions, templates=templates, secure=secure)

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return templates.TemplateResponse(request, "message.html", {
            "title": "Ask your group. Hear every view.",
            "body": "Ask your group a question. Everyone answers anonymously, in their own words, and one report "
                    "shows every view. To respond to a poll, open the link you were given.",
            "look": "home", "link": ("/signin", "Organisers: sign in"), "link_primary": True})

    @app.get("/r/{token}", response_class=HTMLResponse)
    def show_form(request: Request, token: str):
        with sessions() as session:
            state, view = open_link(session, token)
        if state is not LinkState.OPEN:
            return link_page(request, state)
        return form_page(request, token, view)

    @app.post("/r/{token}", response_class=HTMLResponse)
    def send(request: Request, token: str, response: str = Form(""), csrf_token: str = Form("")):
        if not csrf.is_valid(request.cookies, csrf_token, secure):
            return templates.TemplateResponse(request, "message.html", {
                "title": "Please try again",
                "body": "This form expired or was sent from somewhere else. Reopen your link to "
                        "respond; it hasn't been used up."}, status_code=403)
        with sessions() as session:
            outcome = submit(session, settings.master_key, token, response, max_chars)
            if outcome is Outcome.ACCEPTED:
                return RedirectResponse("/thanks", status_code=303)
            if outcome is Outcome.INVALID_LINK:
                return link_page(request, LinkState.INVALID)
            if outcome is Outcome.CLOSED:
                return link_page(request, LinkState.CLOSED)
            if outcome is Outcome.FULL:
                return link_page(request, LinkState.FULL)
            state, view = open_link(session, token)
        if state is not LinkState.OPEN:
            return link_page(request, state)
        return form_page(request, token, view, text=response, status=422,
                         error=ERRORS[outcome].format(max=max_chars))

    # -- the group link: ask for your own link by email (app.members) --------

    def join_page(request: Request, session: Session, token: str, poll, *, email: str = "", error: str | None = None,
                  status: int = 200) -> HTMLResponse:
        csrf_token = csrf.token_for(request.cookies, secure)
        response = templates.TemplateResponse(request, "join.html", {
            "token": token, "number": poll.number, "question": poll.question, "email": email, "error": error,
            "n_so_far": responses_so_far(session, poll) if poll.max_responses is not None else None,
            "csrf_field": csrf.FIELD, "csrf_token": csrf_token}, status_code=status)
        csrf.set_cookie(response, csrf_token, secure)
        return response

    def no_group_link(request: Request, session: Session, poll) -> HTMLResponse | None:
        """The page to show instead if this group link can't be used."""
        if poll is None:
            return templates.TemplateResponse(request, "message.html", {
                "title": "This link isn't valid",
                "body": "Check that you copied the whole link, or ask the organiser for it."}, status_code=404)
        if not is_accepting(poll):
            return link_page(request, LinkState.CLOSED)
        if is_full(session, poll):
            return link_page(request, LinkState.FULL)
        return None

    @app.get("/join/{token}", response_class=HTMLResponse)
    def join(request: Request, token: str):
        with sessions() as session:
            poll = poll_for_group_link(session, token)
            return no_group_link(request, session, poll) or join_page(request, session, token, poll)

    @app.post("/join/{token}", response_class=HTMLResponse)
    def join_request(request: Request, token: str, email: str = Form(""), csrf_token: str = Form("")):
        if not csrf.is_valid(request.cookies, csrf_token, secure):
            return templates.TemplateResponse(request, "message.html", {
                "title": "Please try again",
                "body": "This form expired or was sent from somewhere else. Reopen the link and try again."},
                status_code=403)
        with sessions() as session:
            poll = poll_for_group_link(session, token)
            early = no_group_link(request, session, poll)
            if early is not None:
                return early
            address = normalise_email(email)
            if address is None:
                return join_page(request, session, token, poll, email=email, status=422,
                                 error="That doesn't look like an email address. Please check it.")
            # From here the reply is the same whether or not the address is on the list.
            anyone = poll.max_responses is not None
            if link_request_limiter.allow(f"{poll.id}:{address}"):
                if anyone and not open_poll_limiter.allow(str(poll.owner_id)):
                    return templates.TemplateResponse(request, "message.html", {
                        "title": "No more links today",
                        "body": "This poll has sent as many emails as it can for now. Please try again tomorrow."},
                        status_code=429)
                request_link(session, settings.master_key, poll, address)
        return templates.TemplateResponse(request, "message.html", {
            "title": "Check your email",
            "body": "Your link is on its way. It can take a minute, so check your spam folder too. If you've "
                    "already answered from that address, the link won't work again." if anyone else
                    "If that address is on the organiser's list, your link is on its way. It can take a minute, "
                    "so check your spam folder too. Nothing there? Try the address the organiser has for you, "
                    "or ask them to check the list.",
            "look": "email",
            "link": (f"/join/{token}", "Use a different address")})

    def report_unavailable(request: Request) -> HTMLResponse:
        # One page for an unknown link, a revoked link and a poll with no report yet.
        return templates.TemplateResponse(request, "message.html", {
            "title": "This report isn't available",
            "body": "The link may be mistyped or no longer valid, or the report isn't ready yet. "
                    "Check with the organiser."}, status_code=404)

    @app.get("/report/{token}", response_class=HTMLResponse)
    def report_page(request: Request, token: str):
        with sessions() as session:
            shared = shared_report(session, token)
        if shared is None:
            return report_unavailable(request)
        view = simple_view(load_report(shared.report_json), shared.question, shared.anyone)
        return templates.TemplateResponse(request, "report.html", {
            "view": view, "number": shared.number, "details_url": f"/report/{token}/details"})

    @app.get("/report/{token}/details", response_class=HTMLResponse)
    def report_details(request: Request, token: str):
        with sessions() as session:
            shared = shared_report(session, token)
        if shared is None:
            return report_unavailable(request)
        view = details_view(load_report(shared.report_json), shared.question, settings.config.pipeline,
                            shared.rerun_reason, shared.anyone)
        return templates.TemplateResponse(request, "report_details.html", {
            "view": view, "number": shared.number, "report_url": f"/report/{token}"})

    add_organiser_routes(app, settings=settings, sessions=sessions, templates=templates, mailer=mailer,
                         secure=secure)

    @app.get("/thanks", response_class=HTMLResponse)
    def thanks(request: Request):
        return templates.TemplateResponse(request, "message.html", {
            "title": "Thank you, your response is in",
            "body": "It is stored encrypted, and nobody, including the organiser, can read it. When the poll "
                    "closes, an AI service reads all the responses to write one summary report, which the "
                    "organiser can share with you. You can close this page.",
            "look": "sent"})

    return app
