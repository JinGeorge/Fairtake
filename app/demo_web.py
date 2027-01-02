"""Routes of the public demo (``app.demo``): the front page, starting a workspace, the samples' answers.

Added only when ``FAIRTAKE_DEMO`` is on. ``/`` then replaces the usual front page.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session, sessionmaker

from app import auth, csrf
from app.demo import DemoFull, load_sample, start_workspace
from app.ratelimit import RateLimiter, client_of
from app.report_view import load_report, simple_view
from app.settings import AppSettings
from app.share import latest_report


def add_demo_routes(app: FastAPI, *, settings: AppSettings, sessions: sessionmaker[Session],
                    templates: Jinja2Templates, secure: bool) -> None:
    cfg = settings.config.app.demo
    cookie = auth.cookie_name(secure)
    limiter = RateLimiter(cfg.workspaces_per_hour, window_s=3600)

    def page(request: Request, name: str, ctx: dict, status: int = 200) -> HTMLResponse:
        token = csrf.token_for(request.cookies, secure)
        response = templates.TemplateResponse(request, name, {
            **ctx, "csrf_field": csrf.FIELD, "csrf_token": token}, status_code=status)
        csrf.set_cookie(response, token, secure)
        return response

    def message(request: Request, title: str, body: str, status: int) -> HTMLResponse:
        return page(request, "message.html", {"title": title, "body": body, "link": ("/", "Back to the start")}, status)

    @app.get("/", response_class=HTMLResponse)
    def demo_home(request: Request):
        with sessions() as db:
            organiser = auth.organiser_for(db, request.cookies.get(cookie))
        return page(request, "demo_home.html", {"organiser": organiser, "hours": cfg.workspace_hours})

    @app.post("/demo", response_class=HTMLResponse)
    def demo_start(request: Request, csrf_token: str = Form("")):
        if not csrf.is_valid(request.cookies, csrf_token, secure):
            return message(request, "Please try again", "This page expired. Go back to the start and press the "
                           "button again.", 403)
        with sessions() as db:
            if auth.organiser_for(db, request.cookies.get(cookie)) is not None:
                return RedirectResponse("/polls", status_code=303)
            if not limiter.allow(client_of(request, settings.client_ip_header)):
                return message(request, "Too many workspaces", "You've opened several demo workspaces already. "
                               "Please try again in an hour.", 429)
            try:
                session_id = start_workspace(db, settings.master_key, cfg)
            except DemoFull:
                return message(request, "The demo is busy", "Every demo workspace is in use. Please try again "
                               "later.", 503)
        response = RedirectResponse("/polls", status_code=303)
        response.set_cookie(cookie, session_id, max_age=cfg.workspace_hours * 3600, httponly=True, samesite="lax",
                            secure=secure, path="/")
        return response

    @app.get("/polls/{poll_id}/sample", response_class=HTMLResponse)
    def demo_sample(request: Request, poll_id: uuid.UUID):
        """A sample poll's made-up answers, from the sample file, beside its report if there is one."""
        with sessions() as db:
            organiser = auth.organiser_for(db, request.cookies.get(cookie), datetime.now(UTC))
            if organiser is None:
                return RedirectResponse("/", status_code=303)
            poll = auth.owned_poll(db, organiser.id, poll_id)
            if poll is None or poll.demo_sample is None:
                return page(request, "message.html", {
                    "title": "Poll not found", "body": "There's no poll here, or it isn't one of yours.",
                    "organiser": organiser}, 404)
            row = latest_report(db, poll_id)
            report = simple_view(load_report(row.report_json), poll.question) if row is not None else None
        return page(request, "demo_sample.html", {
            "organiser": organiser, "poll_id": poll_id, "number": poll.number, "question": poll.question,
            "answers": load_sample(poll.demo_sample).responses, "report": report})
