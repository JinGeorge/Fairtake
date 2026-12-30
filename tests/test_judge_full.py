"""Full judge test (spec §22). No network: the judge here is a fake."""

import json

import pytest

from eval import judge_full
from eval.judge import View
from eval.judge_full import RULES, compare, draw, kappa, labelling_text, scores
from pipeline.llm import Completion
from schema.report import PollInput

PIDS = [f"p{i}" for i in range(6)]
VIEWS = [View("v1", "main", "Pool hours", "Extend", "They want alpha.", {"r1": "alpha", "r2": "alpha", "r3": "yes"}),
         View("v2", "main", "Pool hours", "Keep", "They worry about beta.", {"r4": "beta", "r5": "beta <b>x</b>"})]
POLL = PollInput(poll_id="p0", question="Extend the pool hours?",
                 responses=[{"id": r, "text": t} for v in VIEWS for r, t in v.responses.items()])
TEXTS = {pid: {"v1": [f"alpha {i}" for i in range(5)] + ["shared"], "v2": [f"beta {i}" for i in range(5)] + ["Shared."]}
         for pid in PIDS}
DATA = {pid: (POLL, VIEWS) for pid in PIDS}
VIEWS_OF = {pid: VIEWS for pid in PIDS}


@pytest.mark.parametrize("measure", list(RULES))
def test_draw_has_the_agreed_mix_and_no_text_twice(measure):
    rows, items = draw(measure, TEXTS, VIEWS_OF)
    assert (rows, items) == draw(measure, TEXTS, VIEWS_OF)
    rule = RULES[measure]
    planted = [i for i in items if i["planted"]]
    assert (len(planted), len(items) - len(planted)) == (rule["planted"], rule["real"])
    drawn = [(i["poll"], i["claim"].lower().rstrip(".")) for i in items]
    assert len(set(drawn)) == len(drawn)
    assert len({i["poll"] for i in planted}) == len(PIDS)  # spread over the polls
    for i in planted:  # from the other view, and not something this view says too
        assert i["claim"].split()[0] == {"v1": "beta", "v2": "alpha"}[i["view"]]
    assert sum(r["planted"] for part in rows.values() for r in part) == rule["planted"]


def test_draw_refuses_when_too_few_errors_can_be_planted():
    with pytest.raises(ValueError, match="can be planted"):
        draw("coverage", {"p0": {"v1": ["alpha"], "v2": ["beta"]}}, {"p0": VIEWS})


def test_the_labeller_is_not_told_what_is_planted():
    items = [i for m in RULES for i in draw(m, TEXTS, VIEWS_OF)[1]]
    text = labelling_text(items, DATA)
    assert not any(word in text for word in ("planted", "Extend", "Keep"))
    assert all(f"[{i['key']}] {i['claim']}" in text for i in items)
    assert len({i["key"] for i in items}) == 70


def verdicts(measure, missed=0, wrong_real=0, not_errors=0):
    items = draw(measure, TEXTS, VIEWS_OF)[1]
    labels, answers = {}, {pid: {} for pid in PIDS}
    for i in items:
        label = said = not i["planted"]
        if i["planted"] and not_errors:
            label, said, not_errors = True, True, not_errors - 1
        elif i["planted"] and missed:
            said, missed = True, missed - 1
        elif not i["planted"] and wrong_real:
            said, wrong_real = False, wrong_real - 1
        labels[i["key"]], answers[i["poll"]][i["id"]] = label, said
    return items, labels, answers


@pytest.mark.parametrize("measure, mistakes, result", [
    ("faithfulness", {}, "pass"), ("faithfulness", {"missed": 2, "wrong_real": 4}, "pass"),
    ("faithfulness", {"missed": 3}, "fail"), ("faithfulness", {"wrong_real": 7}, "fail"),
    ("faithfulness", {"not_errors": 3}, "pass"), ("faithfulness", {"not_errors": 4}, "inconclusive"),
    ("coverage", {"missed": 2, "wrong_real": 3}, "pass"), ("coverage", {"missed": 3}, "fail"),
    ("coverage", {"wrong_real": 6}, "fail"), ("coverage", {"not_errors": 3}, "inconclusive"),
])
def test_pass_marks(measure, mistakes, result):
    assert compare(measure, *verdicts(measure, **mistakes))["result"] == result


def test_kappa():
    assert kappa([(True, True), (False, False)]) == 1
    assert kappa([(True, True), (True, False), (False, True), (False, False)]) == 0
    assert kappa([(True, True)] * 3) is None


def test_scores_leave_out_planted_rows_and_compare_view_sizes():
    rows = {"p0": [{"id": "a", "view": "v1", "planted": False}, {"id": "b", "view": "v2", "planted": False},
                   {"id": "c", "view": "v2", "planted": True}]}
    assert scores(rows, {"p0": {"a": True, "b": False, "c": True}}, {"p0": VIEWS}) == {
        "all": "1 of 2", "largest_views": "1 of 1", "smaller_views": "0 of 1"}


class FakeJudge:
    provider = "fake"

    def __init__(self):
        self.requests = []

    def complete(self, **request):
        self.requests.append(request)
        kind = request["schema_name"]
        ids = [line.split("`")[1] for line in request["user"].splitlines() if line.startswith("- `")]
        words = {"v1": "alpha", "v2": "beta"}
        if kind == "SplitOutput":
            out = {"views": [{"view": v, "claims": [f"{w} {i}" for i in range(5)]} for v, w in words.items()]}
        elif kind == "ReasonsOutput":
            out = {"views": [{"view": v, "reasons": [{"reason": f"{w} {i}", "response_ids": list(view.responses)[:2]}
                                                      for i in range(5)]}
                             for (v, w), view in zip(words.items(), VIEWS, strict=True)]}
        elif kind == "FaithfulnessOutput":
            out = {"answers": [{"claim_id": i, "supported": True, "response_ids": ["r1", "r4"], "reason": ""} for i in ids]}
        else:
            out = {"answers": [{"reason_id": i, "stated": True, "quote": "They"} for i in ids]}
        return Completion(json.dumps(out), 10, 5)


def test_labels_come_first_and_a_failed_measure_shows_no_scores(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(judge_full, "OUT", tmp_path)
    monkeypatch.setattr(judge_full, "LABELS", tmp_path / "labels.json")
    monkeypatch.setattr(judge_full, "load_data", lambda settings: DATA)
    monkeypatch.setattr(judge_full, "WORKERS", 1)  # the fake polls are identical, so they share cache files
    fake = FakeJudge()
    assert judge_full.main(["test"], fake) == 2 and not fake.requests
    assert judge_full.main(["items"], fake) == 0
    asked = len(fake.requests)
    assert judge_full.main(["items"], fake) == judge_full.main(["test"], fake) == 2
    items = json.loads((tmp_path / "items.json").read_text(encoding="utf-8"))
    # Coverage: the judge's "yes to everything" is right. Faithfulness: it misses every planted error.
    labels = {i["key"]: i["measure"] == "coverage" or not i["planted"] for i in items}
    (tmp_path / "labels.json").write_text(json.dumps(labels))
    assert len(fake.requests) == asked
    assert judge_full.main(["test"], fake) == 0
    got = json.loads((tmp_path / "comparison.json").read_text(encoding="utf-8"))
    assert got["faithfulness"]["result"] == "fail" and got["coverage"]["result"] == "inconclusive"
    assert "scores_unconfirmed" not in json.dumps(got)
    for r in fake.requests:
        assert not any(word in r["system"] + r["user"] for word in ("planted", "gpt", "p0"))


def test_agree_compares_new_labels_with_the_first_ones_and_the_judge(tmp_path, monkeypatch, capsys):
    items = [{"key": f"p:{m[0]}{i}", "poll": "p", "id": f"{m[0]}{i}", "measure": m} for m in RULES for i in range(4)]
    first = {i["key"]: True for i in items}
    new = {**first, "p:f1": False, "p:c2": False}
    judge = {**first, "p:f1": False}
    (tmp_path / "items.json").write_text(json.dumps(items))
    for measure, field in (("faithfulness", "supported"), ("coverage", "stated")):
        (tmp_path / f"{measure}_answers.json").write_text(json.dumps(
            {"p": {i["id"]: {field: judge[i["key"]]} for i in items if i["measure"] == measure}}))
    for name, labels in (("first.json", first), ("new.json", new), ("short.json", {"p:f1": True})):
        (tmp_path / name).write_text(json.dumps(labels))
    monkeypatch.setattr(judge_full, "OUT", tmp_path)
    monkeypatch.setattr(judge_full, "LABELS", tmp_path / "first.json")

    assert judge_full.main(["agree", "--labels", str(tmp_path / "new.json")]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["with the first labels"]["faithfulness"]["agreed"] == "3 of 4"
    assert out["with the first labels"]["coverage"]["differ"] == {"p:c2": False}
    assert out["with the judge"]["faithfulness"] == {"agreed": "4 of 4", "kappa": 1.0, "differ": {}}
    assert judge_full.main(["agree", "--labels", str(tmp_path / "short.json")]) == 2
