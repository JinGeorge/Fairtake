"""End-to-end check (app spec §11 step 6): an eval poll through the app.

Each eval poll's responses are submitted through the member form over HTTP,
the poll is closed and analysed by the worker's job runner, and the stored
report is compared with the pipeline's own output for the same poll, cleaned
the same way.

The LLM is a fake whose answers depend only on each response's text, never on
its id or position. The app numbers responses in random database order and
seeds the shuffle from its own poll id, so with this fake any difference
between the two reports comes from the app, not from the order. Both analysis
modes (``pipeline.mode``) are checked. The live
version of this check, with a real LLM, is ``python -m eval.app_e2e``.

Only ``evalset/polls/`` is read (through ``pipeline.loader``); the answer keys
are never used here.
"""

from __future__ import annotations

import hashlib
import json
import re

import pytest
from fastapi.testclient import TestClient

from app.analyse import build_poll_input, clean_report, request_analyse
from app.main import create_app
from app.models import Poll, Report
from app.polls import close_poll, create_poll
from app.responses import normalise
from app.settings import AppSettings
from pipeline.config import load_config
from pipeline.llm import Completion, LLMClient
from pipeline.loader import list_poll_ids, load_poll
from pipeline.single import run_analysis
from tests.app.test_analyse import run_queued

CFG = load_config()

RESPONSE = re.compile(r'<response id="([^"]+)">(.*?)</response>', re.S)
WRITE_SUB = re.compile(r"## Sub-issue `([a-z0-9_]+)`")
WRITE_STANCE = re.compile(r"### Stance `([a-z0-9_]+)`")
CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')

STANCES = [("yes", "for"), ("no", "against"), ("only_if", "conditional")]
COMMON_POINT = "Members across the stances want the decision explained clearly."

# Fields that differ between the two runs by design: the app's poll id (and
# the seed made from it), and the run number the app assigns.
DIFFERS_BY_DESIGN = ("poll_id",)
META_DIFFERS_BY_DESIGN = ("base_seed", "run_index", "latency_s", "cost_usd")


def _bucket(text: str, salt: str = "") -> int:
    return int.from_bytes(hashlib.sha256((salt + " ".join(text.split())).encode("utf-8")).digest()[:4], "big")


class TextOnlyModel:
    """Answers every pipeline call from the response text alone.

    One sub-issue with three stances. Pass A picks a stance from a hash of the
    text; pass B (the second coding call) disagrees on about one in eight, so
    contested labels and the robustness check are exercised. Very short texts
    are excluded as low content.
    """

    provider = "fake"

    def __init__(self):
        self.coding_calls = 0

    def complete(self, **kw):
        return Completion(json.dumps(getattr(self, "_" + kw["schema_name"])(kw)), 100, 50)

    @staticmethod
    def _stance(text: str, second_pass: bool) -> str:
        i = _bucket(text) % len(STANCES)
        if second_pass and _bucket(text, "b") % 8 == 0:
            i = (i + 1) % len(STANCES)
        return STANCES[i][0]

    def _DesignWire(self, kw):
        return {
            "proposed_exclusions": [], "redact_spans": [],
            "sub_issues": [{"id": "main", "description": "the proposal", "question_type": "stance"}],
            "codebook": [{"sub_issue": "main", "stances": [
                {"id": sid, "label": f"Stance {sid}", "group": group, "definition": f"Members who say {sid}"}
                for sid, group in STANCES
            ]}],
        }

    def _CodingWire(self, kw):
        self.coding_calls += 1
        second_pass = self.coding_calls % 2 == 0
        exclusions, labels = [], []
        for rid, text in RESPONSE.findall(kw["user"]):
            if len(text.split()) < 3:
                exclusions.append({"id": rid, "reason": "low_content"})
                continue
            stance = self._stance(text, second_pass)
            labels.append({"id": rid, "sub_issue": "main", "stance": stance, "group": dict(STANCES)[stance],
                           "evidence": " ".join(text.split()[:3])})
        return {"exclusions": exclusions, "labels": labels}

    def _StrongBaselineOutput(self, kw):
        exclusions, members = [], {sid: [] for sid, _ in STANCES}
        for rid, text in RESPONSE.findall(kw["user"]):
            if len(text.split()) < 3:
                exclusions.append({"id": rid, "reason": "low_content"})
            else:
                members[self._stance(text, False)].append(rid)
        return {"exclusions": exclusions, "sub_issues": [{
            "id": "main", "description": "the proposal", "question_type": "stance", "not_addressed_ids": [],
            "themes": [{"id": sid, "label": f"Stance {sid}", "group": group, "definition": f"Members who say {sid}",
                        "summary": "Unused draft.", "response_ids": members[sid]} for sid, group in STANCES],
        }]}

    def _WriteWire(self, kw):
        summaries, sub = [], None
        for line in kw["user"].splitlines():
            if m := WRITE_SUB.match(line):
                sub = m.group(1)
            elif m := WRITE_STANCE.match(line):
                summaries.append({"sub_issue": sub, "stance": m.group(1),
                                  "summary": f"These members gave varied reasons for {m.group(1)}."})
        ids = sorted({rid for rid, _ in RESPONSE.findall(kw["user"])})
        return {"summaries": summaries, "common_ground": [{"sub_issue": "main", "point": COMMON_POINT, "ids": ids}]}

    def _PrivacyOutput(self, kw):
        return {"flagged": []}


def _client() -> LLMClient:
    return LLMClient(CFG.llm, TextOnlyModel(), cache_dir=None)


def _comparable(report_json: dict) -> dict:
    data = json.loads(json.dumps(report_json))
    for key in DIFFERS_BY_DESIGN:
        data.pop(key, None)
    for key in META_DIFFERS_BY_DESIGN:
        data["meta"].pop(key, None)
    return data


def _submit_through_form(client: TestClient, token: str, text: str) -> None:
    page = client.get(f"/r/{token}")
    assert page.status_code == 200
    csrf_token = CSRF_RE.search(page.text).group(1)
    sent = client.post(f"/r/{token}", data={"response": text, "csrf_token": csrf_token})
    assert sent.status_code in (200, 303), sent.status_code


@pytest.mark.parametrize("mode", ["single", "full"])
@pytest.mark.parametrize("poll_name", list_poll_ids())
def test_eval_poll_through_the_app_matches_the_pipeline(poll_name, mode, db_url, session, engine, sessions,
                                                        master_key, owner):
    eval_poll = load_poll(poll_name)
    # Real members submit from their own devices; here all 40 come from one test client.
    cfg = CFG.model_copy(update={"pipeline": CFG.pipeline.model_copy(update={"mode": mode})})
    web_cfg = cfg.model_copy(update={"app": CFG.app.model_copy(update={"rate_limit_per_minute": 1000})})
    settings = AppSettings(env="dev", database_url=db_url, master_key=master_key, config=web_cfg)
    n = len(eval_poll.responses)

    created = create_poll(session, master_key, CFG.app, owner_id=owner.id, question=eval_poll.question,
                          n_links=n, sub_questions=eval_poll.sub_questions)
    with TestClient(create_app(settings, sessions), follow_redirects=False) as web:
        for token, response in zip(created.tokens, eval_poll.responses, strict=True):
            _submit_through_form(web, token, response.text)
    assert close_poll(session, created.poll_id) == n

    # Every response comes back from storage exactly as the form kept it: none lost, none added.
    poll = session.get(Poll, created.poll_id)
    app_input = build_poll_input(session, master_key, poll)
    assert sorted(r.text for r in app_input.responses) == sorted(normalise(r.text) for r in eval_poll.responses)

    request_analyse(session, created.poll_id)
    _, status = run_queued(engine, sessions, settings, _client())
    assert status == "done"
    session.expire_all()
    [stored] = session.query(Report).filter(Report.poll_id == created.poll_id).all()

    # The pipeline's own run on the same poll, with the same invite count, cleaned the same way.
    reference_input = eval_poll.model_copy(update={"n_invited": poll.n_invited})
    reference = run_analysis(reference_input, cfg, _client()).report

    assert reference.status == "ok"
    assert stored.report_json["meta"]["mode"] == mode
    if mode == "full":
        assert reference.sub_issues[0].contested_count, "the fake should leave some labels contested"
    else:
        assert reference.sub_issues[0].contested_count is None and reference.meta.llm_calls == 3
    assert _comparable(stored.report_json) == _comparable(clean_report(reference, run_index=1))
