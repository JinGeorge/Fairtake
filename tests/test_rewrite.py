"""Rewording only the leaking texts (spec §25) and measuring it. No network."""

import json

import pytest

from eval import check_rewrite
from eval.check_rewrite import meaning, replaced
from pipeline.finalize import LeakChecker
from tests.test_single_mode import SingleModel, run

POLL = "poll2_dues_increase"
SAID = "Could there be a hardship arrangement for owners who can't manage it?"
LEAK = "One asks for a hardship arrangement for owners who can't pay."


class Leaky(SingleModel):
    """Repeats a response in one summary and one common-ground point; the rewrite answers ``texts``."""

    def __init__(self, texts):
        super().__init__(POLL)
        self.texts = texts

    def _WriteWire(self, kw):
        answer = super()._WriteWire(kw)
        answer["summaries"][0]["summary"] = LEAK
        a, b, *_ = self.answer["sub_issues"][0]["themes"]
        ids = [*a["response_ids"][:2], b["response_ids"][0]]
        answer["common_ground"] = [{"sub_issue": "main", "point": p, "ids": ids} for p in ("Costs should be clear.", LEAK)]
        return answer

    def _RewriteWire(self, kw):
        return {"texts": [{"id": i, "text": t} for i, t in self.texts.items()]}


def analyse(texts):
    result, model = run(POLL, Leaky(texts))
    [request] = [c for c in model.calls if c["schema_name"] == "RewriteWire"]
    return result, request, model


def test_the_checker_names_the_repeated_words():
    checker = LeakChecker([SAID, "we need a new roof very soon"], "Raise dues?", [], 5)
    assert checker.repeated(LEAK) == ["a hardship arrangement for owners who can t"]
    assert checker.repeated(f"{LEAK} They need a new roof very soon.") == [
        "a hardship arrangement for owners who can t", "need a new roof very soon"]
    assert checker.repeated("Nothing in common here at all") == []


def test_the_rewrite_sees_the_words_but_no_responses():
    _, request, model = analyse({"t1": "One wants help for those short of money.", "t2": "Help those short of money."})
    assert request["user"].count("- don't repeat: a hardship arrangement for owners who can t") == 2
    assert "<response" not in request["user"] and "Costs should be clear" not in request["user"]
    assert "$" not in request["system"]
    assert len(model.calls) == 5


def test_only_the_leaking_texts_change_and_points_keep_their_ids():
    result, _, _ = analyse({"t1": "One wants help for those short of money.", "t2": "Help those short of money."})
    first, last = result.trace["write_first"], result.trace["write"]
    changed = [k for k, t in check_rewrite.texts_of(first).items() if check_rewrite.texts_of(last)[k] != t]
    assert len(changed) == 2 and changed[1] == "main.common_ground.1"
    points = result.report.sub_issues[0].common_ground
    assert [p.point for p in points] == ["Costs should be clear.", "Help those short of money."]
    assert points[0].response_ids == points[1].response_ids
    assert result.report.meta.leak_replacements == []


@pytest.mark.parametrize("texts", [{}, {"t9": "Unknown."}, {"t1": " ", "t2": ""}, {"t1": LEAK, "t2": LEAK}])
def test_a_text_that_still_leaks_is_replaced_or_dropped(texts):
    result, _, _ = analyse(texts)
    assert len(result.report.meta.leak_replacements) == 2
    assert "hardship arrangement for owners" not in result.report.model_dump_json()
    assert [p.point for p in result.report.sub_issues[0].common_ground] == ["Costs should be clear."]


def row(places=(), rewritten=False):
    return {"job": "j", "replaced": list(places), "rewritten": {"x": {}} if rewritten else {}}


def test_pass_marks():
    summary, point = row(["main.support.summary"], True), row(["main.common_ground.0"], True)
    assert replaced([summary] * 3 + [point] * 4 + [row()] * 38)["passed"]
    assert not replaced([summary] * 4 + [row()] * 41)["passed"]
    before = {"supported": [True] * 10, "stated": [True] * 6 + [False]}
    assert meaning(before, {"supported": [True] * 8, "stated": [True] * 4 + [False] * 3})["passed"]
    assert not meaning(before, {"supported": [True] * 7, "stated": before["stated"]})["passed"]


def test_the_script_stops_at_the_limit_and_judges_only_after_a_pass(tmp_path, monkeypatch, capsys):
    fake = SingleModel(POLL)

    class Replay(check_rewrite.ReplayClient):
        """Groupings from the fake too: the saved ones are not in the repository."""

        def _complete(self, payload):
            if payload["schema_name"] in ("StrongBaselineOutput", "FoundNames"):
                return fake.complete(**payload), True
            return super()._complete(payload)

    monkeypatch.setattr(check_rewrite, "OUT", tmp_path)
    monkeypatch.setattr(check_rewrite, "WRITING", tmp_path)
    monkeypatch.setattr(check_rewrite, "ReplayClient", Replay)
    monkeypatch.setattr(check_rewrite, "WORKERS", 1)
    monkeypatch.setattr(check_rewrite, "list_poll_ids", lambda settings: [POLL])
    assert check_rewrite.main(["meaning", "r1"], fake) == 2
    monkeypatch.setattr(check_rewrite, "MAX_CALLS", 2)
    assert check_rewrite.main(["run", "r1"], fake) == 1
    assert sum(c["schema_name"] == "WriteWire" for c in fake.calls) == 2
    monkeypatch.setattr(check_rewrite, "MAX_CALLS", 20)
    assert check_rewrite.main(["run", "r1"], fake) == 0
    assert json.loads((tmp_path / "r1" / "result.json").read_text())["reports"] == 9
    assert check_rewrite.main(["run", "r1"], fake) == 2
