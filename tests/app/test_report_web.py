"""Report pages over HTTP, and report links (app spec §8, §11 step 4)."""

import io
import logging
import re

import pytest
from fastapi.testclient import TestClient
from report_samples import INTERNAL_MARKERS, dues_report, parking_report, pet_report, stored, too_few_report
from sqlalchemy import select

from app.cli import run as cli_run
from app.logs import RedactingFilter, access_logger
from app.main import create_app
from app.models import PollEvent, Report, ShareLink
from app.settings import AppSettings
from app.share import create_share_link, poll_for_share_token, shared_report
from app.tokens import hash_token
from pipeline.config import load_config

RESPONSE_ID = re.compile(r"\br\d{2}\b")


def _settings(db_url, master_key) -> AppSettings:
    return AppSettings(env="dev", database_url=db_url, master_key=master_key, config=load_config())


@pytest.fixture
def client(db_url, master_key, sessions):
    with TestClient(create_app(_settings(db_url, master_key), sessions), follow_redirects=False) as c:
        yield c


@pytest.fixture
def published(session, new_poll):
    """Store a report for a new poll and make a report link; return the link's token."""

    def _make(report, *, rerun_reason=None, runs=1):
        poll_id, _ = new_poll(n_links=1, question=report.question or "Poll question?")
        for run in range(1, runs + 1):
            session.add(Report(poll_id=poll_id, run_index=run, report_json=stored(report, run),
                               rerun_reason=rerun_reason if run > 1 else None))
        session.commit()
        return create_share_link(session, poll_id)

    return _make


def _get(client, path):
    page = client.get(path)
    assert page.status_code == 200, page.text
    return page.text


# ---------------------------------------------------------------------------
# Report links
# ---------------------------------------------------------------------------


def test_share_links_are_stored_as_hashes_and_logged(session, new_poll):
    poll_id, _ = new_poll(n_links=1)
    token = create_share_link(session, poll_id)
    (link,) = session.scalars(select(ShareLink)).all()
    assert link.token_hash == hash_token(token) and token not in link.token_hash
    assert poll_for_share_token(session, token) == poll_id
    assert "share_link_created" in [e.event for e in session.scalars(select(PollEvent))]


def test_revoked_and_unknown_links_find_nothing(session, new_poll):
    poll_id, _ = new_poll(n_links=1)
    token = create_share_link(session, poll_id)
    assert shared_report(session, token) is None  # no report yet
    session.scalars(select(ShareLink)).one().revoked = True
    session.commit()
    assert poll_for_share_token(session, token) is None
    assert poll_for_share_token(session, "x" * 22) is None
    assert poll_for_share_token(session, "not a token!") is None


def test_cli_prints_a_report_link(db_url, master_key, session, new_poll, capsys):
    poll_id, _ = new_poll(n_links=1)
    assert cli_run(["create-share-link", str(poll_id)], _settings(db_url, master_key)) == 0
    link = capsys.readouterr().out.strip()
    assert link.startswith("http") and "/report/" in link
    assert poll_for_share_token(session, link.rsplit("/", 1)[1]) == poll_id


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------


def test_simple_view_shows_every_view(client, published):
    token = published(pet_report())
    html = _get(client, f"/report/{token}")
    assert "Should residents be allowed to keep pets?" in html
    for label in ("Allow pets", "Allow only small pets", "Ban all pets"):
        assert label in html
    assert "2 of 40 respondents" in html
    assert "Shared across views" in html and "9 respondents who are in favour or against" in html
    assert "What most" not in html
    assert f'href="/report/{token}/details"' in html


def test_hedged_wording_survives_on_the_page(client, published):
    html = _get(client, f"/report/{published(dues_report(), rerun_reason='A late fix', runs=2)}")
    assert "hard to classify, so it isn&#39;t clear whether this is a majority." in html
    assert "narrow majority" not in html
    assert "This is analysis run 2." in html


def test_sub_issues_each_get_a_block(client, published):
    html = _get(client, f"/report/{published(parking_report())}")
    assert "Time limits on visitor parking" in html and "Fines for overstaying" in html
    assert "No view is clearly ahead:" in html and "18 of 40 respondents (45%)" in html and "majority" not in html
    details = _get(client, f"/report/{published(parking_report())}/details")
    assert "By Fairtake&#39;s cut-offs, there is no clear majority." in details


def test_details_view(client, published):
    token = published(dues_report(), rerun_reason="A late fix", runs=2)
    html = _get(client, f"/report/{token}/details")
    assert "Of all respondents" in html and "For and against" in html
    assert "Not settled" in html and "Reason given: A late fix" in html
    assert "What the terms mean" in html and "How this report was made" in html
    assert "off-topic: 1" in html


def test_too_few_responses_shows_the_count_only(client, published):
    token = published(too_few_report())
    for path in (f"/report/{token}", f"/report/{token}/details"):
        html = _get(client, path)
        assert "3 responses were received" in html
        assert "10 links were issued; 3 responses came back." in html
        assert 'class="views"' not in html and "<table" not in html
        assert "Responses not counted" not in html and "Privacy checks" not in html


def test_the_latest_run_is_shown(client, session, published):
    token = published(pet_report(), runs=2, rerun_reason="Fix")
    assert "This is analysis run 2." in _get(client, f"/report/{token}")


@pytest.mark.parametrize("make", [pet_report, dues_report, parking_report, too_few_report])
def test_never_shown_fields_are_absent(client, published, make):
    """§8.3: no response ids, per-response labels or groups, or internal notes, in either view."""
    token = published(make())
    for path in (f"/report/{token}", f"/report/{token}/details"):
        html = _get(client, path)
        assert not RESPONSE_ID.search(html.replace(token, "")), path
        for marker in INTERNAL_MARKERS:
            assert marker not in html
        for field in ("response_ids", "response_groups", "contested_ids", "other_ids", "evidence"):
            assert field not in html


def test_unknown_revoked_and_unready_links_get_one_neutral_page(client, session, new_poll, published):
    poll_id, _ = new_poll(n_links=1)
    unready = create_share_link(session, poll_id)
    revoked = published(pet_report())
    session.scalars(select(ShareLink).where(ShareLink.token_hash == hash_token(revoked))).one().revoked = True
    session.commit()
    pages = [client.get(f"/report/{t}") for t in (unready, revoked, "x" * 22, "bad!token")]
    assert {p.status_code for p in pages} == {404}
    assert len({p.text for p in pages}) == 1
    assert client.get(f"/report/{revoked}/details").status_code == 404


def test_report_pages_are_static_html_with_strict_headers(client, published):
    page = client.get(f"/report/{published(pet_report())}")
    assert "<script" not in page.text and "style=" not in page.text
    assert page.headers["Referrer-Policy"] == "no-referrer"
    assert page.headers["Cache-Control"] == "no-store"


def test_report_readers_do_not_use_up_the_member_link_limit(db_url, master_key, sessions, published, new_poll):
    """Members often share one IP; reading a report must not block anyone from responding."""
    cfg = load_config()
    cfg = cfg.model_copy(update={"app": cfg.app.model_copy(update={"rate_limit_per_minute": 2,
                                                                     "report_rate_limit_per_minute": 3})})
    settings = AppSettings(env="dev", database_url=db_url, master_key=master_key, config=cfg)
    report_token = published(pet_report())
    _, (member_token,) = new_poll(n_links=1)
    with TestClient(create_app(settings, sessions), follow_redirects=False) as c:
        assert [c.get(f"/report/{report_token}").status_code for _ in range(4)] == [200, 200, 200, 429]
        assert c.get(f"/r/{member_token}").status_code == 200  # its own bucket is untouched
        assert c.get(f"/r/{member_token}").status_code == 200
        assert c.get(f"/r/{member_token}").status_code == 429


def test_no_report_token_reaches_a_log_line(client, published):
    token = published(pet_report())
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(RedactingFilter())
    access_logger.addHandler(handler)
    old = access_logger.level
    access_logger.setLevel(logging.INFO)
    try:
        client.get(f"/report/{token}")
        client.get(f"/report/{token}/details")
    finally:
        access_logger.removeHandler(handler)
        access_logger.setLevel(old)
    out = stream.getvalue()
    assert "/report/[token]" in out and "/report/[token]/details" in out
    assert token not in out
