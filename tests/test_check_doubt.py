from itertools import product

import pytest

from eval.check_doubt import CheckedCall, if_one_vote_changes, if_other_placed, verdict
from pipeline.config import load_config
from pipeline.count import majority_kind

P = load_config().pipeline
RULES = (P.clear_majority_exact, P.plurality_margin_exact)


@pytest.mark.parametrize("counts, other, n, expected", [
    ({"a": 24, "b": 13}, 3, 40, set()),  # on the 60% line, and more votes only help the leader
    ({"a": 23, "b": 16}, 1, 40, {("majority", "a")}),  # one short of the line
    ({"a": 22, "b": 17}, 1, 40, set()),  # two short, one unplaced
    ({"a": 20, "b": 19}, 1, 40, {("narrow_majority", "a")}),
    ({"a": 18, "b": 18}, 4, 40, {("narrow_majority", "a"), ("narrow_majority", "b")}),
    ({"a": 23, "b": 17}, 0, 40, set()),  # nothing unplaced
    ({}, 5, 5, set()),  # no views to move to
])
def test_unplaced_responses(counts, other, n, expected):
    assert if_other_placed(counts, other, n, *RULES) == expected


@pytest.mark.parametrize("counts", [{"a": 5, "b": 4, "c": 1}, {"a": 3, "b": 3, "c": 3}, {"a": 7}, {"a": 6, "b": 0}])
@pytest.mark.parametrize("other", range(5))
def test_unplaced_responses_match_trying_every_combination(counts, other):
    n = sum(counts.values()) + other
    every = set()
    for homes in product([*counts, None], repeat=other):
        every.add(majority_kind({v: c + homes.count(v) for v, c in counts.items()}, n, *RULES))
    assert if_other_placed(counts, other, n, *RULES) == every - {majority_kind(counts, n, *RULES)}


@pytest.mark.parametrize("counts, n, expected", [
    ({"a": 24, "b": 16}, 40, {("narrow_majority", "a")}),  # exactly on the line
    ({"a": 25, "b": 15}, 40, set()),  # one above: 24 of 40 and 24 of 39 are still clear
    ({"a": 22, "b": 18}, 40, set()),
    ({"a": 30, "b": 10}, 40, set()),
    ({"a": 1}, 1, {("no_clear_majority", None)}),
])
def test_one_vote(counts, n, expected):
    assert if_one_vote_changes(counts, n, *RULES) == expected


def test_one_vote_can_come_from_outside_the_views():
    assert ("majority", "a") in if_one_vote_changes({"a": 23, "b": 10}, 40, *RULES)
    assert ("majority", "a") in if_one_vote_changes({"a": 23, "b": 17}, 40, *RULES)


def test_leaving_one_out_moves_the_denominator():
    # 20 of 34 is narrow, and moving a vote to it gives 21 of 34, a clear one
    assert if_one_vote_changes({"a": 20, "b": 14}, 34, *RULES) == {("majority", "a")}
    # 3 of 6 is no majority; without one of the others it is 3 of 5
    assert ("majority", "a") in if_one_vote_changes({"a": 3, "b": 2, "c": 1}, 6, *RULES)


def call(poll, *, ok, warned, source="unseen", ambiguous=False):
    return CheckedCall(source, poll, "run1", "main", "stance", ok, ambiguous, {"A": warned, "B": warned})


FAIR = [call(f"p{i}", ok=True, warned=i == 0) for i in range(4)]  # 1 false warning in 4


@pytest.mark.parametrize("calls, passes", [
    ([call("x", ok=False, warned=True), call("y", ok=False, warned=True)], True),
    ([call("x", ok=False, warned=True), call("x", ok=False, warned=True)], False),  # one poll only
    ([call(p, ok=False, warned=p in "xy") for p in "xyzvw"], False),  # 2 of 5 caught
    ([call(p, ok=False, warned=True) for p in "xy"] + [call("z", ok=True, warned=True)], False),  # 2 of 5 false
    ([call(p, ok=False, warned=True) for p in "xy"] + [call("z", ok=True, warned=True, ambiguous=True)], True),
    ([call(p, ok=False, warned=True) for p in "xy"] + [call("z", ok=True, warned=True, source="dev")], True),
    ([], False),  # nothing to catch is not a pass
])
def test_pass_mark(calls, passes):
    assert verdict(FAIR + calls, "A")[0] is passes
