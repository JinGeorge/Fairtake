"""Analyse: jobs, the worker, the in-memory input and the cleaned report (app spec §6, §7, §11 step 3).

The LLM is a fake transport: no network, no API key.
"""

from __future__ import annotations

import dataclasses
import json
import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, insert, select, update
from sqlalchemy.exc import IntegrityError

from app import cli
from app.analyse import (
    META_INTERNAL,
    ORPHANED,
    SUB_ISSUE_INTERNAL,
    AnalyseError,
    build_poll_input,
    claim_next_job,
    fail_orphaned_jobs,
    release_job,
    request_analyse,
    run_job,
)
from app.models import Job, Poll, PollEvent, Report
from app.polls import PollError, close_poll
from app.responses import Outcome, submit
from app.settings import AppSettings
from app.worker import make_client, run_once
from pipeline.config import load_config
from pipeline.llm import Completion, LLMClient
from schema.report import Report as PipelineReport

CFG = load_config()

RESPONSE = re.compile(r'<response id="([^"]+)">(.*?)</response>', re.S)
SUB = re.compile(r"Sub-issue `([a-z0-9_]+)`")
WRITE_SUB = re.compile(r"## Sub-issue `([a-z0-9_]+)`")
WRITE_STANCE = re.compile(r"### Stance `([a-z0-9_]+)`")

EXTEND = [
    "Please extend the hours so working people can swim after dinner.",
    "Longer evening opening would suit our family much better than now.",
    "Open until ten at night, the summer evenings are when we use it.",
    "I would extend them, early mornings and late evenings both matter.",
]
KEEP = [
    "Keep the current times, noise at night bothers the ground floor.",
    "No change please, the lifeguard budget is already stretched thin.",
]
COMMON_POINT = "Members on both sides want the pool area kept safe and quiet for neighbours."


class FakeModel:
    """Answers every pipeline call: stance `extend` (for) or `keep` (against)."""

    provider = "fake"

    def __init__(self, fail: bool = False):
        self.fail = fail
        self.calls = []

    def complete(self, **kw):
        self.calls.append(kw)
        if self.fail:
            raise RuntimeError("provider down; " + EXTEND[0])  # a message holding response text
        return Completion(json.dumps(getattr(self, "_" + kw["schema_name"])(kw)), 100, 50)

    @staticmethod
    def _stance(text):
        return "extend" if any(w in text.lower() for w in ("extend", "longer", "until ten")) else "keep"

    def _DesignWire(self, kw):
        return {
            "proposed_exclusions": [], "redact_spans": [],
            "sub_issues": [{"id": "hours", "description": "pool hours", "question_type": "stance"}],
            "codebook": [{"sub_issue": "hours", "stances": [
                {"id": "extend", "label": "Extend the hours", "group": "for", "definition": "Wants longer hours"},
                {"id": "keep", "label": "Keep the hours", "group": "against", "definition": "Wants no change"},
            ]}],
        }

    def _CodingWire(self, kw):
        labels = []
        for rid, text in RESPONSE.findall(kw["user"]):
            stance = self._stance(text)
            labels.append({"id": rid, "sub_issue": "hours", "stance": stance,
                           "group": "for" if stance == "extend" else "against",
                           "evidence": " ".join(text.split()[:3])})
        return {"exclusions": [], "labels": labels}

    def _StrongBaselineOutput(self, kw):
        members = {"extend": [], "keep": []}
        for rid, text in RESPONSE.findall(kw["user"]):
            members[self._stance(text)].append(rid)
        return {"exclusions": [], "sub_issues": [{
            "id": "hours", "description": "pool hours", "question_type": "stance", "not_addressed_ids": [],
            "themes": [
                {"id": "extend", "label": "Extend the hours", "group": "for", "definition": "Wants longer hours",
                 "summary": "Unused draft.", "response_ids": members["extend"]},
                {"id": "keep", "label": "Keep the hours", "group": "against", "definition": "Wants no change",
                 "summary": "Unused draft.", "response_ids": members["keep"]},
            ]}]}

    def _WriteWire(self, kw):
        summaries, sub = [], None
        for line in kw["user"].splitlines():
            if m := WRITE_SUB.match(line):
                sub = m.group(1)
            elif m := WRITE_STANCE.match(line):
                summaries.append({"sub_issue": sub, "stance": m.group(1),
                                  "summary": f"These members gave varied reasons for {m.group(1)}."})
        ids = sorted({rid for rid, _ in RESPONSE.findall(kw["user"])})
        return {"summaries": summaries, "common_ground": [{"sub_issue": "hours", "point": COMMON_POINT, "ids": ids}]}

    def _PrivacyOutput(self, kw):
        return {"flagged": []}


@pytest.fixture
def settings(db_url, master_key):
    return AppSettings(env="dev", database_url=db_url, master_key=master_key, config=CFG)


def fake_client(fail=False):
    model = FakeModel(fail)
    return LLMClient(CFG.llm, model, cache_dir=None), model


@pytest.fixture
def closed_poll(session, master_key, app_cfg, new_poll):
    """A closed poll with the given responses; returns its id."""

    def _make(texts=EXTEND + KEEP):
        poll_id, tokens = new_poll(n_links=len(texts) + 2)
        for token, text in zip(tokens, texts):
            assert submit(session, master_key, token, text, app_cfg.max_response_chars) is Outcome.ACCEPTED
        close_poll(session, poll_id)
        return poll_id

    return _make


def run_queued(engine, sessions, settings, client):
    with engine.connect() as conn:
        job_id = claim_next_job(conn)
        assert job_id is not None
        try:
            return job_id, run_job(sessions, settings, job_id, client)
        finally:
            release_job(conn, job_id)


def analyse(session, engine, sessions, settings, poll_id, *, fail=False, reason=None):
    request_analyse(session, poll_id, rerun_reason=reason)
    client, model = fake_client(fail)
    job_id, status = run_queued(engine, sessions, settings, client)
    session.expire_all()
    return session.get(Job, job_id), status, model


def reports(session, poll_id):
    return session.scalars(select(Report).where(Report.poll_id == poll_id).order_by(Report.run_index)).all()


def events(session, poll_id):
    return [(e.event, e.detail) for e in session.scalars(
        select(PollEvent).where(PollEvent.poll_id == poll_id).order_by(PollEvent.created_at))]


# ---------------------------------------------------------------------------
# Building the input
# ---------------------------------------------------------------------------


def test_input_is_built_in_memory_with_fresh_ids_and_a_stable_order(session, master_key, closed_poll):
    poll_id = closed_poll()
    poll = session.get(Poll, poll_id)
    first = build_poll_input(session, master_key, poll)
    again = build_poll_input(session, master_key, poll)
    assert first == again  # a re-run sees the same input
    assert [r.id for r in first.responses] == [f"r{i:02d}" for i in range(1, 7)]
    assert sorted(r.text for r in first.responses) == sorted(EXTEND + KEEP)
    assert first.poll_id == str(poll_id) and first.question == poll.question
    assert first.n_invited == 8 and first.sub_questions is None


# ---------------------------------------------------------------------------
# A run end to end
# ---------------------------------------------------------------------------


def test_analyse_stores_a_cleaned_report(session, engine, sessions, settings, closed_poll):
    poll_id = closed_poll()
    job, status, model = analyse(session, engine, sessions, settings, poll_id)

    assert status == "done" and job.status == "done" and job.stage is None and job.error is None
    assert session.get(Poll, poll_id).status == "analysed"
    [stored] = reports(session, poll_id)
    assert stored.run_index == 1 and stored.rerun_reason is None
    report = PipelineReport.model_validate(stored.report_json)  # still a valid report
    assert report.status == "ok" and report.n_respondents == 6 and report.meta.run_index == 1
    assert [(t.stance_id, t.count) for t in report.sub_issues[0].themes] == [("extend", 4), ("keep", 2)]
    assert ("analysed", "run 1") in events(session, poll_id)

    # The model saw r01…, never a database id.
    prompts = " ".join(c["user"] for c in model.calls)
    assert 'id="r01"' in prompts and str(poll_id) not in prompts


def test_stored_report_holds_no_per_response_data(session, engine, sessions, settings, closed_poll):
    poll_id = closed_poll()
    analyse(session, engine, sessions, settings, poll_id)
    data = reports(session, poll_id)[0].report_json
    text = json.dumps(data)

    for key in ("response_ids", "trace", "evidence", *SUB_ISSUE_INTERNAL, *META_INTERNAL):
        assert f'"{key}"' not in text
    for response in EXTEND + KEEP:
        assert response not in text
        assert " ".join(response.split()[:3]) not in text  # nor the evidence quotes
    assert not re.search(r'"r\d{2}"', text)


def test_common_ground_says_who_shares_it(session, engine, sessions, settings, closed_poll):
    poll_id = closed_poll()
    analyse(session, engine, sessions, settings, poll_id)
    [point] = reports(session, poll_id)[0].report_json["sub_issues"][0]["common_ground"]
    assert point == {"point": COMMON_POINT, "n_respondents": 6, "groups": ["for", "against"],
                     "stance_ids": ["extend", "keep"]}


def test_too_few_responses_is_honoured(session, engine, sessions, settings, closed_poll):
    # The gate is off in config.yaml (min_respondents 1); the app must still honour it when it's on.
    gated = dataclasses.replace(settings, config=CFG.model_copy(
        update={"pipeline": CFG.pipeline.model_copy(update={"min_respondents": 5})}))
    poll_id = closed_poll(EXTEND[:3])
    job, status, model = analyse(session, engine, sessions, gated, poll_id)
    assert status == "done" and model.calls == []
    data = reports(session, poll_id)[0].report_json
    assert data["status"] == "too_few_responses" and data["n_received"] == 3
    assert data["sub_issues"] == []


# ---------------------------------------------------------------------------
# Runs once; re-runs need a reason
# ---------------------------------------------------------------------------


def test_runs_once_and_a_rerun_needs_a_reason(session, engine, sessions, settings, closed_poll):
    poll_id = closed_poll()
    analyse(session, engine, sessions, settings, poll_id)

    for reason in (None, "", "   "):
        with pytest.raises(PollError, match="re-run needs a reason"):
            request_analyse(session, poll_id, rerun_reason=reason)
        session.rollback()

    job, status, _ = analyse(session, engine, sessions, settings, poll_id, reason="  Labels  looked wrong ")
    assert status == "done" and job.rerun_reason == "Labels looked wrong"
    first, second = reports(session, poll_id)
    assert (first.run_index, second.run_index) == (1, 2)
    assert second.rerun_reason == "Labels looked wrong" and second.report_json["meta"]["run_index"] == 2
    assert first.report_json["meta"]["run_index"] == 1  # the first report is kept as it was
    assert ("rerun_requested", "Labels looked wrong") in events(session, poll_id)


@pytest.mark.parametrize("state", ["open", "draft", "analysing"])
def test_only_closed_polls_can_be_analysed(session, new_poll, state):
    poll_id, _ = new_poll()
    session.execute(update(Poll).where(Poll.id == poll_id).values(status=state))
    session.commit()
    with pytest.raises(PollError):
        request_analyse(session, poll_id)


def test_analyse_refusals(session, new_poll, closed_poll):
    empty, _ = new_poll()
    close_poll(session, empty)
    with pytest.raises(PollError, match="no responses"):
        request_analyse(session, empty)
    session.rollback()

    poll_id = closed_poll()
    with pytest.raises(PollError, match="not a re-run"):
        request_analyse(session, poll_id, rerun_reason="why not")
    session.rollback()

    session.execute(update(Poll).where(Poll.id == poll_id).values(wrapped_key=None))
    session.commit()
    with pytest.raises(PollError, match="deleted"):
        request_analyse(session, poll_id)
    session.rollback()

    with pytest.raises(PollError, match="no such poll"):
        request_analyse(session, uuid.uuid4())


def test_one_active_job_per_poll(session, closed_poll):
    poll_id = closed_poll()
    request_analyse(session, poll_id)
    with pytest.raises(PollError, match="already being analysed"):
        request_analyse(session, poll_id)
    session.rollback()
    # The database refuses it too, whatever the service does.
    with pytest.raises(IntegrityError):
        session.execute(insert(Job).values(id=uuid.uuid4(), poll_id=poll_id, status="queued",
                                           created_at=datetime.now(UTC)))
    session.rollback()


# ---------------------------------------------------------------------------
# Failures
# ---------------------------------------------------------------------------


def test_a_failed_run_keeps_the_error_type_only_and_can_be_retried(session, engine, sessions, settings,
                                                                   closed_poll):
    poll_id = closed_poll()
    job, status, _ = analyse(session, engine, sessions, settings, poll_id, fail=True)
    assert status == "failed" and job.status == "failed" and job.error == "LLMError"
    assert session.get(Poll, poll_id).status == "failed"
    assert reports(session, poll_id) == []
    assert ("analyse_failed", "LLMError") in events(session, poll_id)
    assert EXTEND[0] not in json.dumps(events(session, poll_id))

    # A retry is not a re-run: no reason, and the report is run 1.
    job, status, _ = analyse(session, engine, sessions, settings, poll_id)
    assert status == "done"
    assert [r.run_index for r in reports(session, poll_id)] == [1]


def test_a_failed_rerun_leaves_the_report_standing(session, engine, sessions, settings, closed_poll):
    poll_id = closed_poll()
    analyse(session, engine, sessions, settings, poll_id)
    _, status, _ = analyse(session, engine, sessions, settings, poll_id, fail=True, reason="check")
    assert status == "failed"
    assert session.get(Poll, poll_id).status == "analysed"
    assert len(reports(session, poll_id)) == 1


def test_shredded_mid_queue_fails_cleanly(session, engine, sessions, settings, closed_poll):
    poll_id = closed_poll()
    request_analyse(session, poll_id)
    session.execute(update(Poll).where(Poll.id == poll_id).values(wrapped_key=None))
    session.commit()
    job_id, status = run_queued(engine, sessions, settings, fake_client()[0])
    assert status == "failed"
    assert session.get(Job, job_id).error == "KeyShreddedError"


# ---------------------------------------------------------------------------
# No LLM cache
# ---------------------------------------------------------------------------


def test_run_job_refuses_a_cache(sessions, settings, tmp_path):
    client = LLMClient(CFG.llm, FakeModel(), cache_dir=tmp_path)
    with pytest.raises(AnalyseError, match="cache"):
        run_job(sessions, settings, uuid.uuid4(), client)


def test_worker_client_never_caches(settings):
    with_cache = CFG.model_copy(update={"llm": CFG.llm.model_copy(update={"cache_dir": "results/.llm_cache"})})
    client = make_client(AppSettings(env="dev", database_url=settings.database_url,
                                     master_key=settings.master_key, config=with_cache))
    assert client.cache_dir is None


# ---------------------------------------------------------------------------
# Claiming and the worker
# ---------------------------------------------------------------------------


def test_two_workers_never_claim_the_same_job(engine, session, closed_poll):
    first, second = closed_poll(), closed_poll()
    request_analyse(session, first)
    request_analyse(session, second)
    with engine.connect() as a, engine.connect() as b:
        claimed = {claim_next_job(a), claim_next_job(b)}
        assert claim_next_job(b) is None
    assert len(claimed) == 2 and None not in claimed
    assert {j.status for j in session.scalars(select(Job))} == {"running"}


def test_orphaned_jobs_are_failed_but_live_ones_are_not(engine, session, closed_poll):
    poll_id = closed_poll()
    request_analyse(session, poll_id)
    with engine.connect() as worker:
        job_id = claim_next_job(worker)
        assert fail_orphaned_jobs(session) == []  # its worker holds the lock
        release_job(worker, job_id)  # the worker stops without finishing
    assert fail_orphaned_jobs(session) == [job_id]
    session.expire_all()
    job = session.get(Job, job_id)
    assert job.status == "failed" and job.error == ORPHANED
    assert session.get(Poll, poll_id).status == "failed"


def test_worker_round_closes_expired_polls_and_runs_a_job(engine, sessions, session, settings, closed_poll,
                                                          new_poll):
    expired, _ = new_poll()
    session.execute(update(Poll).where(Poll.id == expired)
                    .values(closes_at=datetime.now(UTC) - timedelta(minutes=1)))
    session.commit()
    poll_id = closed_poll()
    request_analyse(session, poll_id)

    client, _ = fake_client()
    assert run_once(engine, sessions, settings, client) is True
    assert run_once(engine, sessions, settings, client) is False
    session.expire_all()
    assert session.get(Poll, expired).status == "closed"
    assert session.get(Poll, poll_id).status == "analysed"
    assert session.scalar(select(func.count()).select_from(Report)) == 1


def test_cli_queues_and_shows_a_job(settings, closed_poll, session, capsys):
    poll_id = closed_poll()
    assert cli.run(["analyse", str(poll_id)], settings) == 0
    assert cli.run(["job", str(poll_id)], settings) == 0
    assert "queued" in capsys.readouterr().out
    assert cli.run(["analyse", str(poll_id)], settings) == 1  # already queued
