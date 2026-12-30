"""Measuring a new writing prompt (spec §24). No network."""

import json

import pytest

from eval import find_common_ground as fcg
from eval.find_common_ground import counted_part, found, summary_check
from pipeline import call3_write
from pipeline.config import load_config
from tests.test_single_mode import SingleModel, run, with_pipeline

POLLS = ["p1", "p2", "p3", "p4", "p5"]


def points(useful, useless=0, polls=5):
    """One useful point in each of ``useful`` reports, spread over ``polls`` polls."""
    jobs = [f"{POLLS[i % polls]}|{i // polls}" for i in range(useful)] + ["p1|9"] * useless
    rows = [{"key": f"c{i}", "poll": j[:2], "source": j} for i, j in enumerate(jobs)]
    return rows, {f"c{i}": {"useful": i < useful} for i in range(len(jobs))}


@pytest.mark.parametrize("args, passed", [
    ((8,), True), ((7,), False), ((8, 5), True), ((8, 6), False), ((9, 0, 3), True), ((8, 0, 2), False), ((0,), False),
])
def test_pass_mark(args, passed):
    assert found(*points(*args), POLLS)["passed"] is passed


def test_summaries_may_drop_by_five_points_at_most():
    old = {"supported": [True] * 100, "stated": [True] * 80 + [False] * 20}
    assert summary_check({"supported": [True] * 95 + [False] * 5, "stated": old["stated"]}, old)["passed"]
    assert not summary_check({"supported": [True] * 94 + [False] * 6, "stated": old["stated"]}, old)["passed"]
    assert not summary_check({"supported": old["supported"], "stated": [True] * 74 + [False] * 26}, old)["passed"]


@pytest.mark.parametrize("n", [3, 7])
def test_the_writing_prompt_states_the_configured_minimum(n):
    _, model = run("poll2_dues_increase", cfg=with_pipeline(min_group=n))
    [write] = [c for c in model.calls if c["schema_name"] == "WriteWire"]
    assert f"At least {n} respondents" in write["system"] and "$" not in write["system"]


def test_points_with_too_few_people_or_one_side_are_still_dropped():
    class Points(SingleModel):
        def _WriteWire(self, kw):
            themes = sorted(self.answer["sub_issues"][0]["themes"], key=lambda t: -len(t["response_ids"]))
            a, b = themes[0]["response_ids"], themes[1]["response_ids"]
            return {**super()._WriteWire(kw), "common_ground": [
                {"sub_issue": "main", "point": p, "ids": ids}
                for p, ids in (("Two people.", [a[0], b[0]]), ("One side.", a[:3]), ("Kept.", [*a[:2], b[0]]))]}

    result, _ = run("poll2_dues_increase", Points("poll2_dues_increase"))
    plain, _ = run("poll2_dues_increase")
    assert [p.point for p in result.report.sub_issues[0].common_ground] == ["Kept."]
    assert counted_part(result.report) == counted_part(plain.report)


def test_wordings_are_limited_and_summaries_wait_for_a_pass(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(fcg, "OUT", tmp_path)
    for args in (["try", "a4"], ["try", "b3"], ["try", "c1"], ["summaries", "a1"]):
        assert fcg.main(args, SingleModel("poll2_dues_increase")) == 2
    (tmp_path / "a1").mkdir()
    (tmp_path / "a1" / "result.json").write_text(json.dumps({"passed": False}))
    assert fcg.main(["summaries", "a1"], None) == fcg.main(["try", "a1"], None) == 2


def test_the_call_limit_holds(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(fcg, "OUT", tmp_path)
    monkeypatch.setattr(fcg, "MAX_CALLS", 2)
    monkeypatch.setattr(fcg, "list_poll_ids", lambda settings: ["poll2_dues_increase"])

    class Replay(fcg.ReplayClient):
        """Groupings from the fake too: the saved ones are not in the repository."""

        def _complete(self, payload):
            if payload["schema_name"] in ("StrongBaselineOutput", "FoundNames"):
                return fake.complete(**payload), True
            return super()._complete(payload)

    fake = SingleModel("poll2_dues_increase")
    fake.provider = "fake"
    monkeypatch.setattr(fcg, "ReplayClient", Replay)
    monkeypatch.setattr(fcg, "WORKERS", 1)
    assert fcg.main(["try", "a1"], fake) == 1
    assert sum(c["schema_name"] == "WriteWire" for c in fake.calls) == 2


def test_the_prompt_asks_for_the_same_rule_as_the_code():
    assert "$min_group" in (call3_write.load_prompt.__globals__["PROMPTS"] / "call3_write.md").read_text(encoding="utf-8")
    assert load_config().pipeline.min_group == 3


def test_every_report_is_held_to_the_same_reasons(monkeypatch):
    settings = load_config()
    report = run("poll2_dues_increase")[0].report
    views = [t for t in report.sub_issues[0].themes if t.count >= 3 and t.summary]
    monkeypatch.setattr(fcg, "split_call", lambda c, p, vs: {v.id: ["claim"] for v in vs})
    monkeypatch.setattr(fcg, "faithfulness_call", lambda c, p, vs, rows: {r["id"]: {"supported": True} for r in rows})
    monkeypatch.setattr(fcg, "stated_call", lambda c, vs, rows: {r["id"]: {"stated": r["claim"] == "x"} for r in rows})
    monkeypatch.setattr(fcg, "reasons_call", lambda *a: pytest.fail("the reasons are listed once per poll"))
    reasons = {f"v{i}": ["x", "y"] for i in range(1, len(views) + 1)}
    got = fcg.judge_summaries(None, settings, "poll2_dues_increase", report, reasons)
    assert [r["claim"] for r in got["stated"]] == ["x", "y"] * len(views)
    assert sum(r["yes"] for r in got["stated"]) == len(views) and len(got["supported"]) == len(views)
