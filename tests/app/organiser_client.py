"""Helpers for organiser tests: an app with a capturing mailer, and signed-in clients."""

from __future__ import annotations

import re
import uuid

from fastapi.testclient import TestClient

from app import csrf
from app.main import create_app
from app.settings import AppSettings
from pipeline.config import load_config

CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')
LINKS_RE = re.compile(r'<textarea id="links"[^>]*>([^<]*)</textarea>')


def make_settings(db_url, master_key, *, env="dev", pipeline: dict | None = None, **app_overrides) -> AppSettings:
    cfg = load_config()
    app_overrides = {"min_links_per_poll": 1, **app_overrides}  # most tests need only a link or two
    cfg = cfg.model_copy(update={"app": cfg.app.model_copy(update=app_overrides)})
    if pipeline:
        cfg = cfg.model_copy(update={"pipeline": cfg.pipeline.model_copy(update=pipeline)})
    return AppSettings(env=env, database_url=db_url, master_key=master_key, config=cfg)


class Outbox(list):
    """A mailer that keeps (to, link) pairs instead of sending."""

    def __call__(self, to: str, link: str) -> None:
        self.append((to, link))

    def token_for(self, to: str) -> str:
        link = [link for addr, link in self if addr == to][-1]
        return link.rsplit("/", 1)[1]


def build_app(db_url, master_key, sessions, pipeline: dict | None = None, **app_overrides):
    outbox = Outbox()
    app = create_app(make_settings(db_url, master_key, pipeline=pipeline, **app_overrides), sessions, mailer=outbox)
    return app, outbox


def csrf_token(client: TestClient, path: str = "/signin") -> str:
    """A valid CSRF token for this client (loads a page to get the cookie if needed)."""
    token = client.cookies.get(csrf.cookie_name(False))
    if not token:
        client.get(path)
        token = client.cookies.get(csrf.cookie_name(False))
    return token


def request_link(client: TestClient, email: str):
    return client.post("/signin", data={"email": email, "csrf_token": csrf_token(client)})


def sign_in(app, outbox: Outbox, email: str | None = None) -> TestClient:
    """A new client, signed in as ``email`` through the real magic-link flow."""
    email = email or f"{uuid.uuid4().hex[:8]}@example.test"
    client = TestClient(app, follow_redirects=False)
    assert request_link(client, email).status_code == 200
    token = outbox.token_for(email)
    r = client.post(f"/signin/{token}", data={"csrf_token": csrf_token(client)})
    assert r.status_code == 303 and r.headers["location"] == "/polls", r.text
    client.email = email
    return client


def create_poll_via_form(client: TestClient, *, question="Should the pool open later?", links=3,
                         sub_questions="", closes_at="", tz="+00:00") -> tuple[uuid.UUID, list[str]]:
    r = client.post("/polls/new", data={
        "question": question, "sub_questions": sub_questions, "links": str(links), "closes_at": closes_at,
        "tz": tz, "csrf_token": csrf_token(client, "/polls")})
    assert r.status_code == 200, r.text
    member_links = LINKS_RE.search(r.text).group(1).split()
    poll_id = uuid.UUID(re.search(r'href="/polls/([0-9a-f-]{36})"', r.text).group(1))
    return poll_id, [link.rsplit("/", 1)[1] for link in member_links]


def respond(client: TestClient, token: str, text: str) -> None:
    page = client.get(f"/r/{token}")
    assert page.status_code == 200
    r = client.post(f"/r/{token}", data={"response": text, "csrf_token": CSRF_RE.search(page.text).group(1)},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/thanks", r.text


def post(client: TestClient, path: str, **data):
    return client.post(path, data={"csrf_token": csrf_token(client, "/polls"), **data})
