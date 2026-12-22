"""Double call, acceptable calls and the keep-or-switch rule (spec §7, §8.3, §8.6). No network."""

import json
from itertools import product

import pytest

from baseline import double_call
from eval.decide import decide, format_decision, main
from eval.keys import _acceptable_calls, load_truth
from eval.run_all import run_all, run_seed
from eval.score import score_report
from pipeline.count import majority_kind
from pipeline.llm import Completion, LLMClient, LLMError
from pipeline.loader import load_poll
from schema.report import NOT_ADDRESSED
from tests.test_baselines import SETTINGS, KeyTransport, perfect_answer
from tests.test_scorer import CFG, POLLS, report_from_truth

CLEAR, MARGIN = CFG.pipeline.clear_majority_exact, CFG.pipeline.plurality_margin_exact


# ---------------------------------------------------------------------------
# Acceptable calls
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("poll_id", POLLS)
def test_expected_call_is_always_acceptable(poll_id):
    for sub in load_truth(poll_id, CFG).sub_issues:
        assert sub.expected_stance in sub.acceptable_stance
        assert (sub.expected_group is None) == (sub.acceptable_group is None)
        assert sub.expected_group is None or sub.expected_group in sub.acceptable_group


def test_polls_without_alternatives_accept_only_the_expected_call():
    for poll_id in ("poll1_pool_hours", "poll2_dues_increase", "poll3_pet_policy"):
        (sub,) = load_truth(poll_id, CFG).sub_issues
        assert sub.acceptable_stance == {sub.expected_stance}


def test_poll4_fines_accepts_both_sides_of_the_threshold():
    limit, fines = load_truth("poll4_parking_rules", CFG).sub_issues
    assert fines.acceptable_stance == {("narrow_majority", "oppose"), ("majority", "oppose")}
    assert fines.acceptable_group == {("narrow_majority", "against"), ("majority", "against")}
    assert limit.acceptable_stance == {("majority", "support")}


def test_acceptable_calls_match_a_full_enumeration():
    """Two sub-issues, a response the key excludes, and a reading that leaves no view at all."""
    per_sub = {"a": {"r1": "yes", "r2": "yes", "r3": "no", "r4": "no", "r5": "yes"},
               "b": {"r1": "yes", "r2": "no", "r3": "no", "r4": NOT_ADDRESSED, "r5": "no"}}
    accepts = {("r4", "a"): frozenset({NOT_ADDRESSED}), ("r5", "a"): frozenset({"no"}),
               ("r6", "b"): frozenset({"yes"}), ("r2", "b"): frozenset({"yes", NOT_ADDRESSED})}
    groups = {"yes": "for", "no": "against"}
    ids = ["r1", "r2", "r3", "r4", "r5", "r6"]
    slots = [(r, s) for r in ids for s in ("a", "b")]
    options = [sorted({per_sub[s].get(r, NOT_ADDRESSED)} | accepts.get((r, s), frozenset())) for r, s in slots]
    expected = {"a": set(), "b": set()}
    for combo in product(*options):
        reading = dict(zip(slots, combo))
        inside = [r for r in ids if any(reading[r, s] != NOT_ADDRESSED for s in ("a", "b"))]
        for s in ("a", "b"):
            counts = {v: sum(reading[r, s] == v for r in inside) for v in groups}
            expected[s].add(majority_kind(counts, len(inside), CLEAR, MARGIN))
    for s in ("a", "b"):
        stance, group = _acceptable_calls(s, ["a", "b"], per_sub, {"r6": "no_position"}, accepts, groups, CLEAR, MARGIN)
        assert stance == expected[s] and len(stance) > 1
        assert group == {(k, {"yes": "for", "no": "against"}.get(v)) for k, v in expected[s]}


def test_unacceptable_call_stays_unacceptable():
    truth = load_truth("poll2_dues_increase", CFG)
    moved = [r for r, v in truth.sub_issues[0].labels.items() if v == "reject"][:3]
    s = score_report(report_from_truth("poll2_dues_increase", relabel={r: "s_approve" for r in moved}), CFG)
    assert s["majority_calls_acceptable"] == 0.0


# ---------------------------------------------------------------------------
# Double call
# ---------------------------------------------------------------------------


def shifted_answer(poll_id, source, target, k):
    """The perfect answer with ``k`` responses moved between themes and every id renamed."""
    answer = json.loads(json.dumps(perfect_answer(poll_id)))
    themes = {t["id"]: t for t in answer["sub_issues"][0]["themes"]}
    themes[target]["response_ids"] += themes[source]["response_ids"][:k]
    del themes[source]["response_ids"][:k]
    for t in themes.values():
        t["id"] = "renamed_" + t["id"]
    answer["sub_issues"][0]["id"] = "renamed_sub"
    return answer


class Sequenced:
    provider = "fake"

    def __init__(self, *answers):
        self.answers, self.seeds = list(answers), []

    def complete(self, **kwargs):
        self.seeds.append(kwargs["seed"])
        return Completion(json.dumps(self.answers[len(self.seeds) - 1]), 100, 50)


def double(poll_id, *answers):
    transport = Sequenced(*answers)
    report, _ = double_call.run(load_poll(poll_id, CFG), SETTINGS, LLMClient(SETTINGS.llm, transport, cache_dir=None), 1)
    return report, transport


def test_double_call_agrees_when_only_ids_differ():
    report, transport = double("poll2_dues_increase", perfect_answer("poll2_dues_increase"),
                               shifted_answer("poll2_dues_increase", "approve", "reject", 0))
    sub = report.sub_issues[0]
    assert sub.stance_result.robust is True and sub.group_result.robust is True
    assert sub.stance_result.unsettled_by is None
    assert report.meta.llm_calls == 2 and len(set(transport.seeds)) == 2


def test_double_call_agrees_on_the_same_leader_under_other_ids():
    poll = "poll1_pool_hours"
    report, _ = double(poll, perfect_answer(poll), shifted_answer(poll, "extend", "keep", 0))
    assert report.sub_issues[0].stance_result.robust is True


def test_double_call_warns_when_the_kind_differs():
    poll = "poll2_dues_increase"
    report, _ = double(poll, perfect_answer(poll), shifted_answer(poll, "reject", "approve", 3))
    sub = report.sub_issues[0]
    assert sub.stance_result.robust is False and sub.stance_result.alt_kinds == ["narrow_majority"]
    assert sub.group_result.robust is False
    assert sub.stance_result.kind == "no_clear_majority"  # the first run is the report


def test_double_call_warns_when_only_the_leader_differs():
    first = report_from_truth("poll1_pool_hours")
    second = first.model_copy(deep=True)
    themes = second.sub_issues[0].themes
    second.sub_issues[0].stance_result.stance_id = themes[1].stance_id
    result = double_call.compare(first, second).sub_issues[0].stance_result
    assert result.robust is False and result.alt_kinds == []


def test_double_call_matches_sub_issues_by_content():
    first = report_from_truth("poll4_parking_rules")
    second = report_from_truth("poll4_parking_rules", reverse_subs=True, sub_ids={"fines": "x", "visitor_limit": "y"})
    assert all(s.stance_result.robust and s.group_result.robust for s in double_call.compare(first, second).sub_issues)
    second.sub_issues.pop(0)  # the second run has no view on fines
    marks = {s.id: s.stance_result.robust for s in double_call.compare(first, second).sub_issues}
    assert marks == {"visitor_limit": True, "fines": False}


def test_double_call_reuses_the_strong_run_and_seeds_do_not_overlap(tmp_path):
    poll = "poll1_pool_hours"
    transport = KeyTransport({poll: {"StrongBaselineOutput": perfect_answer(poll)}})
    client = LLMClient(SETTINGS.llm, transport, cache_dir=tmp_path / "cache")
    scores = run_all(["double", "strong"], 3, [poll], SETTINGS, client, tmp_path / "out", workers=3)
    assert len(transport.calls) == 6  # 3 single calls plus 3 second calls
    assert [s["system"] for s in scores] == ["double"] * 3 + ["strong"] * 3
    assert json.loads((tmp_path / "out/double/poll1_pool_hours_run1.output.json").read_text("utf-8"))["second"]
    seeds = [run_seed(poll, k) + d for k in range(1, 6) for d in (0, 1, 2, double_call.SECOND_SEED_OFFSET)]
    assert len(set(seeds)) == len(seeds)


def test_failed_run_is_retried_once(tmp_path, monkeypatch):
    poll, tries = "poll1_pool_hours", []

    def flaky(p, settings, client, seed):
        tries.append(seed)
        if len(tries) == 1:
            raise LLMError("timeout")
        return report_from_truth(poll), None

    monkeypatch.setitem(run_all.__globals__["SYSTEMS"], "strong", flaky)
    (score,) = run_all(["strong"], 1, [poll], SETTINGS, None, tmp_path)
    assert score["scored"] and score["first_error"] == "timeout" and "error" not in score
    assert len(tries) == 2 and tries[0] == tries[1]


# ---------------------------------------------------------------------------
# Decision rule
# ---------------------------------------------------------------------------

N_POLLS = 12


def scores(silent, *, runs_wrong=2, false_warnings=None, recall=None, leaks=None, failed=()):
    """``silent``: system -> how many polls are wrong without a warning in ``runs_wrong`` runs."""
    rows = []
    for system in ("pipeline", "strong", "double"):
        warned = (false_warnings or {}).get(system, 0)
        for i in range(N_POLLS):
            for run in (1, 2, 3):
                wrong = i < silent[system] and run <= runs_wrong
                robust = None if system == "strong" else not (i >= N_POLLS - warned)
                rows.append({
                    "system": system, "poll_id": f"p{i:02}", "run": run, "scored": True,
                    "majority_calls": [{"level": "stance", "correct": not wrong, "acceptable": not wrong, "ambiguous": False,
                                        "robust": robust}],
                    "minority_recall": (recall or {}).get(system, 1.0),
                    "leakage": {"total": (leaks or {}).get(system, 0)},
                })
    for system, poll, run in failed:
        row = next(r for r in rows if (r["system"], r["poll_id"], r["run"]) == (system, poll, run))
        row.clear()
        row.update({"system": system, "poll_id": poll, "run": run, "error": "timeout"})
    return rows


@pytest.mark.parametrize("silent,choice", [
    ({"pipeline": 1, "strong": 4, "double": 3}, "pipeline"),  # exactly at both margins
    ({"pipeline": 2, "strong": 4, "double": 4}, "strong"),  # only 2 fewer than the single call
    ({"pipeline": 1, "strong": 4, "double": 2}, "double"),  # only 1 fewer than the double call
    ({"pipeline": 1, "strong": 3, "double": 2}, "strong"),
    ({"pipeline": 0, "strong": 0, "double": 0}, "strong"),  # a tie goes to the simplest
])
def test_choice_at_the_margins(silent, choice):
    assert decide(scores(silent)).choice == choice


WINS = {"pipeline": 0, "strong": 5, "double": 5}


def test_pipeline_loses_if_it_warns_too_often():
    assert decide(scores(WINS, false_warnings={"pipeline": 3})).choice == "pipeline"  # exactly 25%
    assert decide(scores(WINS, false_warnings={"pipeline": 4})).choice == "strong"


def test_warning_where_several_results_are_acceptable_is_not_a_false_alarm():
    rows = scores(WINS, false_warnings={"pipeline": 4})
    for r in rows:
        if r["poll_id"] == "p11":
            r["majority_calls"][0]["ambiguous"] = True
    d = decide(rows)
    assert d.tallies["pipeline"].false_warning_rate == pytest.approx(3 / 11) and d.choice == "strong"
    for r in rows:
        if r["poll_id"] == "p10":
            r["majority_calls"][0]["ambiguous"] = True
    assert decide(rows).choice == "pipeline"  # 2 of 10


def test_an_unwarned_wrong_call_still_counts_where_several_results_are_acceptable():
    rows = scores({"pipeline": 3, "strong": 3, "double": 3})
    for r in rows:
        r["majority_calls"][0]["ambiguous"] = True
    assert len(decide(rows).tallies["pipeline"].silent_polls) == 3


def test_only_poll4_fines_is_ambiguous_on_the_dev_set():
    found = {(p, c["sub_issue"]) for p in POLLS
             for c in score_report(report_from_truth(p), CFG)["majority_calls"] if c["ambiguous"]}
    assert found == {("poll4_parking_rules", "fines")}


def test_pipeline_loses_on_minority_recall_or_leakage():
    assert decide(scores(WINS, recall={"pipeline": 0.9})).choice == "strong"
    assert decide(scores(WINS, leaks={"pipeline": 1})).choice == "strong"


def test_one_silently_wrong_run_does_not_count():
    d = decide(scores({"pipeline": 0, "strong": 5, "double": 5}, runs_wrong=1))
    assert d.tallies["strong"].silent_polls == [] and d.choice == "strong"


def test_a_warned_wrong_call_is_not_silent():
    rows = scores({"pipeline": 3, "strong": 3, "double": 3})
    for r in rows:
        if r["system"] == "pipeline":
            for c in r["majority_calls"]:
                c["robust"] = c["acceptable"]
    d = decide(rows)
    assert d.tallies["pipeline"].silent_polls == [] and d.tallies["pipeline"].false_warning_rate == 0
    assert d.choice == "pipeline"


def test_runs_without_a_report_count_as_silently_wrong():
    failed = [("pipeline", "p11", 1), ("pipeline", "p11", 2)]
    d = decide(scores({"pipeline": 0, "strong": 0, "double": 0}, failed=failed))
    assert d.tallies["pipeline"].silent_polls == ["p11"] and d.tallies["pipeline"].failed_runs == 2


def test_incomplete_results_are_refused():
    with pytest.raises(ValueError, match="need runs 1 to 3"):
        decide(scores(WINS)[1:])
    with pytest.raises(ValueError, match="no scores"):
        decide([])


def test_cli_prints_the_decision(tmp_path, capsys):
    path = tmp_path / "scores.json"
    path.write_text(json.dumps(scores(WINS)), encoding="utf-8")
    assert main([str(path)]) == 0
    assert "Decision: pipeline" in capsys.readouterr().out
    assert format_decision(decide(scores(WINS))).count("[x]") == 6
    path.write_text("[]", encoding="utf-8")
    assert main([str(path)]) == 2
