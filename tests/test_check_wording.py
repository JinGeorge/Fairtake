"""The wording check, on small made-up keys and reports."""

from types import SimpleNamespace

import pytest

from eval import check_wording
from eval.check_wording import CheckedHeadline, check_report, summary


def ids(start, n):
    return [f"r{i:02d}" for i in range(start, start + n)]


def _report(kind, **views):
    start, themes = 1, []
    for stance, count in views.items():
        themes.append(SimpleNamespace(stance_id=stance, count=count, response_ids=ids(start, count)))
        start += count
    return SimpleNamespace(poll_id="p", n_respondents=start - 1, sub_issues=[
        SimpleNamespace(id="main", themes=themes, stance_result=SimpleNamespace(kind=kind))])


def _truth(**views):
    start, labels = 1, {}
    for view, count in views.items():
        labels |= dict.fromkeys(ids(start, count), view)
        start += count
    sub = SimpleNamespace(id="main", labels=labels, groups=dict.fromkeys(views), counts=views)
    return SimpleNamespace(sub_issues=[sub], n_respondents=start - 1)


@pytest.mark.parametrize("truth, report, leader_ok, error", [
    (dict(yes=22, no=13), dict(a=20, b=15), True, -2),
    (dict(yes=22, no=13), dict(a=22, b=13), True, 0),
    (dict(yes=20, no=20), dict(a=20, b=20), True, 0),  # a tie reported as a tie
    (dict(yes=20, no=20), dict(a=21, b=19), False, 1),  # a tie reported as a lead
    (dict(yes=16, no=19), dict(a=19, b=16), False, 3),  # the wrong view leads
])
def test_leader_and_count_error(monkeypatch, truth, report, leader_ok, error):
    monkeypatch.setattr(check_wording, "load_truth", lambda *_: _truth(**truth))
    monkeypatch.setattr(check_wording, "score_report", lambda *_: {
        "majority_calls": [{"level": "stance", "sub_issue": "main", "acceptable": True},
                           {"level": "group", "sub_issue": "main", "acceptable": False}]})
    (row,) = check_report("dev", "run1", _report("plurality", **report), None)
    assert (row.leader_ok, row.count_error, row.level_ok) == (leader_ok, error, True)


@pytest.mark.parametrize("level_ok", [True, False])
def test_a_close_split_is_right_when_the_call_is(monkeypatch, level_ok):
    monkeypatch.setattr(check_wording, "load_truth", lambda *_: _truth(yes=19, no=20))
    monkeypatch.setattr(check_wording, "score_report", lambda *_: {
        "majority_calls": [{"level": "stance", "sub_issue": "main", "acceptable": level_ok}]})
    (row,) = check_report("dev", "run1", _report("no_clear_majority", a=20, b=19), None)
    assert row.leader_ok is level_ok


def test_summary_counts_each_kind_of_error():
    rows = [CheckedHeadline("dev", "p", "run1", "main", ok, True, e, e * 2.5) for ok, e in ((True, 0), (False, -2), (False, 6))]
    text = summary(rows)
    assert "3 results; level wrong 2, largest view wrong 0" in text
    assert "exact 1, off by 1-2 1, by 3 or more 1 (most 6)" in text and "15 points" in text
