"""Judge pilot and small test (spec §20, §21). No network: the judge here is a fake."""

import json

import pytest

from eval import judge
from eval.judge import (
    ClaimAnswer, CountedTransport, CoverageAnswer, FaithfulnessOutput, View, checked_claim, checked_coverage, compare,
    StatedAnswer, checked_stated, judge_poll, labelling_text, planted_per_poll, reasons_call, sample_items, small_compare,
    small_items, split_poll, stated_call, used_items, with_planted,
)
from eval.label_page import page_items, render
from pipeline.config import load_config
from pipeline.llm import Completion, LLMClient, LLMError
from schema.report import PollInput

VIEWS = [View("v1", "main", "Pool hours", "Extend", "They want evening swims and more family time.",
              {"r1": "I work late", "r2": "More time with <b>kids</b>", "r3": "Yes"}),
         View("v2", "main", "Pool hours", "Keep", "They worry about noise and cost.",
              {"r4": "Too noisy", "r5": "Costs too much", "r6": "Lifeguards are tired"})]
SPLIT = {"v1": ["Some people want evening swims.", "Some people want family time."],
         "v2": ["Some people worry about noise.", "Some people worry about cost."]}
POLL = PollInput(poll_id="p1", question="Extend the pool hours?",
                 responses=[{"id": r, "text": t} for v in VIEWS for r, t in v.responses.items()])


class FakeJudge:
    provider = "fake"

    def __init__(self, fail=False):
        self.requests, self.fail = [], fail

    def complete(self, **request):
        self.requests.append(request)
        if self.fail:
            raise TimeoutError
        user = request["user"]
        if request["schema_name"] == "SplitOutput":
            out = {"views": [{"view": v, "claims": c} for v, c in SPLIT.items()]}
        elif request["schema_name"] == "FaithfulnessOutput":
            ids = [line.split("`")[1] for line in user.splitlines() if line.startswith("- `c")]
            out = {"answers": [{"claim_id": c, "supported": True, "response_ids": ["r1"], "reason": ""} for c in ids]}
        else:
            ids = [part.split('"')[0] for part in user.split('<response id="')[1:]]
            out = {"answers": [{"item_id": i, "main_reason": "", "verdict": "covered", "quote": "noise"} for i in ids]}
        return Completion(json.dumps(out), 10, 5)


def client(tmp_path, transport, **limits):
    cfg = load_config()
    counted = CountedTransport(transport, tmp_path / "calls.jsonl", limits.get("total", 60), limits.get("now"))
    return LLMClient(cfg.judge.as_llm(cfg.llm), counted, cache_dir=tmp_path / "cache")


def test_judge_settings_fill_every_slot_and_have_no_hidden_retries():
    cfg = load_config()
    llm = cfg.judge.as_llm(cfg.llm)
    assert set(llm.models.model_dump().values()) == {cfg.judge.model}
    assert llm.max_retries == 0


@pytest.mark.parametrize("said, ids, supported, changed", [
    (True, ["r1"], True, False), (True, ["r4", "r1"], True, False),
    (True, [], False, True), (True, ["r4"], False, True),  # r4 holds another view
    (False, ["r1"], False, False),
])
def test_supported_needs_a_response_of_the_view(said, ids, supported, changed):
    got = checked_claim(ClaimAnswer(claim_id="c1", supported=said, response_ids=ids, reason=""), VIEWS[0].responses)
    assert (got["supported"], got["changed_by_code"]) == (supported, changed)


@pytest.mark.parametrize("verdict, quote, expected", [
    ("covered", "Evening  swims", "covered"), ("covered", '"family time."', "covered"),
    ("covered", "", "not_covered"), ("covered", " . ", "not_covered"), ("covered", "late work", "not_covered"),
    ("no_reason", "", "no_reason"), ("not_covered", "evening swims", "not_covered"),
])
def test_covered_needs_words_of_the_summary(verdict, quote, expected):
    answer = CoverageAnswer(item_id="v1-r1", main_reason="", verdict=verdict, quote=quote)
    assert checked_coverage(answer, VIEWS[0].summary)["verdict"] == expected


@pytest.mark.parametrize("ids", [["c1"], ["c1", "c2", "c3"], ["c1", "c2", "c2"]])
def test_missing_unknown_and_repeated_ids_are_rejected(ids):
    data = {"answers": [{"claim_id": i, "supported": False, "response_ids": [], "reason": ""} for i in ids]}
    with pytest.raises(ValueError, match="missing ids"):
        FaithfulnessOutput.model_validate(data, context={"ids": ["c1", "c2"]})


def test_planted_errors_come_from_another_view_and_are_repeatable():
    rows = with_planted("p1", SPLIT, VIEWS, 2)
    assert rows == with_planted("p1", SPLIT, VIEWS, 2)
    assert [r["id"] for r in rows] == [f"c{i}" for i in range(1, 7)]
    for r in rows:
        assert (r["claim"] in SPLIT[r["view"]]) is not r["planted"]
    assert sum(r["planted"] for r in rows) == 2
    with pytest.raises(ValueError, match="can be planted"):
        with_planted("p1", SPLIT, VIEWS, 5)


def test_planted_errors_are_spread_over_the_polls():
    assert sorted(planted_per_poll("abcdef", 8).values()) == [1, 1, 1, 1, 2, 2]
    assert set(planted_per_poll("abcde", 5).values()) == {1}


def test_judge_never_sees_what_is_planted_or_who_wrote_the_report(tmp_path):
    fake = FakeJudge()
    llm = client(tmp_path, fake)
    claims = split_poll(llm, POLL, VIEWS, 1)
    answers = judge_poll(llm, POLL, VIEWS, claims)
    assert len(fake.requests) == 3
    for r in fake.requests:
        sent = (r["system"] + r["user"]).lower()
        assert not any(word in sent for word in ("planted", "single", "baseline", "gpt", "pipeline", "p1"))
    assert "<b>" not in fake.requests[1]["user"]  # response text stays escaped
    # r1 belongs to v1 only, and "noise" is only in v2's summary
    assert {c["view"] for c in claims if answers["claims"][c["id"]]["supported"]} == {"v1"}
    assert {i.split("-")[0] for i, a in answers["coverage"].items() if a["verdict"] == "covered"} == {"v2"}


def test_call_limits_count_failures_and_earlier_commands_but_not_cached_answers(tmp_path):
    fake = FakeJudge()
    split_poll(client(tmp_path, fake, total=2), POLL, VIEWS, 1)
    split_poll(client(tmp_path, fake, total=2), POLL, VIEWS, 1)  # from the cache
    assert len(fake.requests) == 1
    claims = with_planted("p1", SPLIT, VIEWS, 1)
    failing = FakeJudge(fail=True)
    with pytest.raises(LLMError, match="TimeoutError"):
        judge_poll(client(tmp_path, failing, total=2), POLL, VIEWS, claims)
    with pytest.raises(LLMError, match="limit of 2 calls"):
        judge_poll(client(tmp_path, fake, total=2), POLL, VIEWS, claims)
    with pytest.raises(LLMError, match="stopped after 1 calls"):
        judge_poll(client(tmp_path, fake, now=1), POLL, VIEWS, claims)
    log = [json.loads(line) for line in (tmp_path / "calls.jsonl").read_text().splitlines()]
    assert [r["call"] for r in log] == [1, 2, 3]
    assert log[1]["error"] == "TimeoutError"


def test_a_failed_call_stops_the_command(tmp_path):
    failing = FakeJudge(fail=True)
    llm = client(tmp_path, failing)
    with pytest.raises(LLMError, match="TimeoutError"):
        split_poll(llm, POLL, VIEWS, 1)
    with pytest.raises(LLMError, match="an earlier call failed"):
        split_poll(llm, POLL, VIEWS, 1)
    assert len(failing.requests) == 1


def sample():
    claims = {f"p{i}": with_planted(f"p{i}", SPLIT, VIEWS, n) for i, n in enumerate((2, 2, 1, 1, 1, 1), 1)}
    return claims, sample_items(claims, {pid: VIEWS for pid in claims})


def test_sample_has_the_agreed_mix():
    claims, items = sample()
    assert items == sample()[1]
    assert len({i["key"] for i in items}) == len(items) == 30
    assert sum(i.get("planted", False) for i in items) == 8
    assert sum(i["kind"] == "coverage" for i in items) == 10
    real = [(i["poll"], i["view"]) for i in items if i["kind"] == "claim" and not i["planted"]]
    assert len(set(real)) == 12  # one from each of the 12 views


def test_a_second_round_uses_nothing_from_the_first():
    claims, items = sample()
    skip = used_items(items, claims)
    assert len(skip) == 30
    again = {pid: with_planted(pid, SPLIT, VIEWS, 1, judge.SEED + 1, skip) for pid in claims}
    fresh = sample_items(again, {pid: VIEWS for pid in claims}, judge.SEED + 1, skip)
    assert sum(i.get("planted", False) for i in fresh) == 6
    assert not used_items(fresh, again) & skip


def test_label_page_does_not_reveal_planted_claims():
    claims, items = sample()
    shown = page_items(items, {pid: (POLL, VIEWS) for pid in claims}, claims)
    html = render(shown)
    assert "planted" not in html and "__ITEMS__" not in html
    assert "<b>" not in html
    assert [s["key"] for s in shown] == [i["key"] for i in items]
    assert all(len(s["responses"]) == (3 if i["kind"] == "claim" else 1) for s, i in zip(shown, items, strict=True))


def verdicts(missed=0, wrong_real=0, not_errors=0):
    """Labels and judge answers for the sample, with the given numbers of mistakes."""
    _, items = sample()
    labels, answers = {}, {pid: {"claims": {}, "coverage": {}} for pid in {i["poll"] for i in items}}
    for i in items:
        if i["kind"] == "coverage":
            labels[i["key"]] = "covered"
            answers[i["poll"]]["coverage"][i["id"]] = {"verdict": "covered"}
            continue
        real = not i["planted"]
        if i["planted"] and not_errors:
            real, not_errors = True, not_errors - 1
        said = real
        if i["planted"] and not real and missed:
            said, missed = True, missed - 1
        elif not i["planted"] and wrong_real:
            said, wrong_real = False, wrong_real - 1
        labels[i["key"]] = "supported" if real else "not_supported"
        answers[i["poll"]]["claims"][i["id"]] = {"supported": said}
    return items, labels, answers


@pytest.mark.parametrize("mistakes, result", [
    ({}, "pass"), ({"missed": 1, "wrong_real": 4}, "pass"), ({"wrong_real": 6}, "fail"), ({"missed": 2}, "fail"),
    ({"not_errors": 2}, "pass"), ({"not_errors": 3}, "inconclusive"),
])
def test_pass_mark(mistakes, result):
    got = compare(*verdicts(**mistakes))
    assert got["result"] == result
    assert got["agreed"] == 30 - mistakes.get("missed", 0) - mistakes.get("wrong_real", 0)


def test_unlabelled_items_are_refused():
    items, labels, answers = verdicts()
    labels.popitem()
    with pytest.raises(ValueError, match="1 items are not labelled"):
        compare(items, labels, answers)


@pytest.mark.parametrize("command", ["test", "compare"])
def test_test_reports_are_not_judged_before_the_labels_exist(command, monkeypatch, capsys):
    monkeypatch.setattr(judge, "LABELS", {n: judge.REPO_ROOT / "eval" / "no_such_labels.json" for n in (1, 2)})
    assert judge.main([command]) == judge.main([command, "--round", "2"]) == 2
    assert "label the items first" in capsys.readouterr().err


# --- Coverage by reason (spec §21) ---


@pytest.mark.parametrize("said, quote, stated, changed", [
    (True, "Noise and cost", True, False), (True, "They worry ... cost", True, False),
    (True, "They worry \u2026 parking", False, True), (True, "", False, True), (True, "...", False, True),
    (False, "noise", False, False),
])
def test_stated_needs_words_of_the_summary(said, quote, stated, changed):
    got = checked_stated(StatedAnswer(reason_id="c1", stated=said, quote=quote), VIEWS[1].summary)
    assert (got["stated"], got["changed_by_code"]) == (stated, changed)


class FakeReasons:
    provider = "fake"

    def __init__(self):
        self.requests = []

    def complete(self, **request):
        self.requests.append(request)
        if request["schema_name"] == "ReasonsOutput":
            out = {"views": [
                {"view": "v1", "reasons": [{"reason": "Some people work late.", "response_ids": ["r1", "r2"]},
                                           {"reason": "One person.", "response_ids": ["r1", "r1"]},
                                           {"reason": "Another view.", "response_ids": ["r1", "r4"]}]},
                {"view": "v2", "reasons": [{"reason": "Some people dislike noise.", "response_ids": ["r4", "r5"]}]}]}
        else:
            ids = [line.split("`")[1] for line in request["user"].splitlines() if line.startswith("- `c")]
            out = {"answers": [{"reason_id": i, "stated": True, "quote": "noise"} for i in ids]}
        return Completion(json.dumps(out), 10, 5)


def test_only_shared_reasons_are_kept_and_nothing_gives_a_planted_one_away(tmp_path):
    fake = FakeReasons()
    llm = client(tmp_path, fake)
    reasons = reasons_call(llm, POLL, VIEWS)
    assert reasons == {"v1": ["Some people work late."], "v2": ["Some people dislike noise."]}
    rows = with_planted("p1", reasons, VIEWS, 1)
    stated_call(llm, VIEWS, rows)
    first, second = (r["user"] for r in fake.requests)
    assert not any(v.summary in first for v in VIEWS)
    assert "<b>" not in first
    for word in ("planted", "Extend", "Keep"):
        assert word not in fake.requests[1]["system"] + second


def small_sample():
    reasons = {"v1": [f"Reason a{i}." for i in range(5)], "v2": [f"Reason b{i}." for i in range(5)]}
    rows = {pid: with_planted(pid, reasons, VIEWS, 2) for pid in ("p1", "p2")}
    return small_items(rows)


def test_small_sample_mix_and_labelling_text():
    items = small_sample()
    assert items == small_sample()
    assert len({i["key"] for i in items}) == 12 and sum(i["planted"] for i in items) == 4
    real = [(i["poll"], i["view"]) for i in items if not i["planted"]]
    assert all(real.count(v) == 2 for v in set(real)) and len(set(real)) == 4
    text = labelling_text(items, {pid: (POLL, VIEWS) for pid in ("p1", "p2")})
    assert "planted" not in text.lower()
    assert all(i["key"] in text for i in items)


@pytest.mark.parametrize("missed, wrong_real, not_errors, result", [
    (0, 0, 0, "go on"), (1, 1, 0, "go on"), (2, 0, 0, "stop"), (0, 3, 0, "stop"), (0, 0, 1, "go on"),
    (0, 0, 2, "inconclusive"),
])
def test_small_test_mark(missed, wrong_real, not_errors, result):
    items, labels, answers = small_sample(), {}, {"p1": {}, "p2": {}}
    for i in items:
        label = said = not i["planted"]
        if i["planted"] and not_errors:
            label = said = True
            not_errors -= 1
        elif i["planted"] and missed:
            said, missed = True, missed - 1
        elif not i["planted"] and wrong_real:
            said, wrong_real = False, wrong_real - 1
        labels[i["key"]] = label
        answers[i["poll"]][i["id"]] = {"stated": said, "quote": ""}
    assert small_compare(items, labels, answers)["result"] == result


def test_small_test_is_refused_until_every_item_is_labelled(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(judge, "SMALL_OUT", tmp_path)
    monkeypatch.setattr(judge, "SMALL_LABELS", tmp_path / "labels.json")
    (tmp_path / "items.json").write_text(json.dumps(small_sample()))
    fake = FakeReasons()
    assert judge.small("small-test", load_config(), fake) == 2
    (tmp_path / "labels.json").write_text(json.dumps({small_sample()[0]["key"]: True}))
    assert judge.small("small-test", load_config(), fake) == 2
    assert not fake.requests
    assert "label exactly" in capsys.readouterr().err
