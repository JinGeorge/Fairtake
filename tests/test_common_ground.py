"""Judge for common ground (spec §23). No network: the judge here is a fake."""

import json

import pytest

from eval import common_ground as cg
from eval.common_ground import (
    MIN_USEFUL, PLANTED, REAL, PlantOutput, PointAnswer, checked_point, choose_planted, compare, labelling_text, pick,
    planted_rows, rows_of, score, sides_of, with_keys,
)
from pipeline.config import load_config
from pipeline.llm import Completion, LLMError
from schema.report import CommonGround, SubIssueReport, Theme

TEXTS = {"r1": "quiet rules please", "r2": "quiet", "r3": "longer", "r4": "noise <b>late</b>", "r5": "noise", "r6": "eh"}


def theme(sid, group, ids):
    return Theme(stance_id=sid, label=sid.title(), group=group, summary="", count=len(ids), of_total=6, of_addressed=6,
                 x_of_y="", kind="minority", response_ids=ids)


def sub(groups=("for", "against"), points=()):
    return SubIssueReport.model_construct(
        id="main", description="Pool hours", common_ground=list(points),
        themes=[theme("extend", groups[0], ["r1", "r2", "r3"]), theme("keep", groups[1], ["r4", "r5"])])


class FakeReport:
    poll_id, question = "p0", "Extend the pool hours?"

    def __init__(self, *subs):
        self.sub_issues = subs


def answer(ids, specific=True, new=True):
    return PointAnswer(point_id="c1", supporting_ids=ids, specific=specific, new=new, reason="")


def test_sides_are_groups_or_views_when_there_are_no_groups():
    assert sides_of(sub()) == {"r1": "for", "r2": "for", "r3": "for", "r4": "against", "r5": "against"}
    assert sides_of(sub((None, None)))["r4"] == "keep"
    assert sides_of(sub(("for", None))) == {"r1": "for", "r2": "for", "r3": "for"}


@pytest.mark.parametrize("ids, shared", [
    (["r1", "r4"], True), (["r1", "r2"], False), ([], False),
    (["r1", "r5"], False),    # r5 was not cited by the point
    (["r1", "r999"], False),  # made up
    (["r1", "r6"], False),    # cited, but on no side
])
def test_code_decides_whether_a_point_is_shared(ids, shared):
    got = checked_point(answer(ids), {"r1": "for", "r2": "for", "r4": "against", "r6": ""})
    assert (got["shared"], got["useful"]) == (shared, shared)


def test_useful_needs_all_three_parts():
    sides = {"r1": "for", "r4": "against"}
    assert not checked_point(answer(["r1", "r4"], specific=False), sides)["useful"]
    assert not checked_point(answer(["r1", "r4"], new=False), sides)["useful"]


def test_planted_errors_cite_two_sides():
    out = PlantOutput(one_sided="Quiet rules matter.", one_sided_view="extend", one_sided_ids=["r1", "r4", "r77"],
                      vague="Noise matters.", restating="They differ on hours.")
    rows = planted_rows(FakeReport(), sub(), TEXTS, out)
    assert set(rows) == set(PLANTED)
    assert all(set(r["sides"].values()) == {"for", "against"} and r["planted"] == k for k, r in rows.items())
    out.one_sided_ids = ["r77"]
    assert "one_sided" not in planted_rows(FakeReport(), sub(), TEXTS, out)


def point_row(poll, point, planted=None):
    return {"poll": poll, "question": "Q?", "topic": "T", "views": ["A", "B"], "point": point, "source": "planted" if planted else "s",
            "sides": {"r1": "for", "r4": "against"}, "responses": {"r1": "one", "r4": "two"}, "planted": planted}


def test_pick_spreads_and_skips_near_repeats():
    rows = [point_row("a", f"word{i} thing{i} other{i}") for i in range(5)]
    rows += [point_row("a", "word1 thing1 other1 more"), point_row("b", "word1 thing1 other1")]
    got = pick(rows, 6, "s")
    assert {r["poll"] for r in got[:2]} == {"a", "b"}
    assert len({r["point"].split()[0] for r in got if r["poll"] == "a"}) == 5
    with pytest.raises(ValueError, match="only 6 of 7"):
        pick(rows, 7, "s")


def drawn():
    places = {f"p{i}": {k: point_row(f"p{i}", f"{k} {i}", k) for k in PLANTED} for i in range(18)}
    planted = choose_planted(places)
    real = [point_row(f"p{i % 18}", f"real {i}") for i in range(REAL)]
    return with_keys(real + planted, "s")


def test_the_items_have_the_agreed_mix_and_the_labeller_is_not_told():
    items = drawn()
    assert {k: sum(i["planted"] == k for i in items) for k in PLANTED} == PLANTED
    assert len({i["poll"] for i in items if i["planted"]}) == 16  # one per poll while polls last
    assert len({i["key"] for i in items}) == 40
    text = labelling_text([{**i, "point": "P"} for i in items])
    assert not any(word in text for word in ("planted", *PLANTED))
    assert "(for) r1: one" in text


@pytest.mark.parametrize("mistakes, result", [
    ({}, "pass"), ({"missed": 2, "wrong_real": 4}, "pass"), ({"missed": 3}, "fail"), ({"wrong_real": 7}, "fail"),
    ({"not_errors": 4}, "pass"), ({"not_errors": 5}, "inconclusive"),
    ({"useless": REAL - MIN_USEFUL}, "pass"), ({"useless": REAL - MIN_USEFUL + 1}, "inconclusive"),
])
def test_pass_marks(mistakes, result):
    left = {"missed": 0, "wrong_real": 0, "not_errors": 0, "useless": 0} | mistakes

    def use(name):
        left[name] -= 1
        return left[name] >= 0

    items, labels, answers = drawn(), {}, {}
    for i in items:
        label = said = not i["planted"]
        if i["planted"]:
            if use("not_errors"):
                label = said = True
            elif use("missed"):
                said = True
        elif use("useless"):
            label = said = False
        elif use("wrong_real"):
            said = False
        labels[i["key"]] = {"shared": label, "specific": True, "new": True}
        answers[i["key"]] = {"shared": said, "specific": True, "new": True, "useful": said}
    assert compare(items, labels, answers)["result"] == result


def test_scores_count_reports_with_and_without_points():
    good = {"useful": True, "shared": True, "specific": True, "new": True}
    rows = [{"key": "c1", "set": "dev", "source": "a"}, {"key": "c2", "set": "dev", "source": "a"}]
    got = score(rows, {"c1": good, "c2": {**good, "useful": False, "new": False}}, [("dev", 2), ("dev", 0), ("unseen", 0)])
    assert got["dev"] == {"useful": "1 of 2 points", "shared": "2 of 2", "specific": "2 of 2", "new": "1 of 2",
                          "reports_without_points": "1 of 2", "reports_with_a_useful_point": "1 of 2"}
    assert got["unseen"]["useful"] == "0 of 0 points"


class FakeJudge:
    """Says yes to everything, and plants the same three errors everywhere."""

    provider = "fake"

    def __init__(self):
        self.requests = []

    def complete(self, **request):
        self.requests.append(request)
        user = request["user"]
        if request["schema_name"] == "PlantOutput":
            view = user.split("## View `")[1].split("`")[0]
            rid = user.split('id="')[1].split('"')[0]
            out = {"one_sided": "o", "one_sided_view": view, "one_sided_ids": [rid], "vague": "v", "restating": "r"}
        else:
            keys = [line.split("`")[1] for line in user.splitlines() if line.startswith("## Point `")]
            ids = [part.split('"')[0] for part in user.split('id="')[1:]]
            out = {"answers": [{"point_id": k, "supporting_ids": ids, "specific": True, "new": True, "reason": ""}
                               for k in keys]}
        return Completion(json.dumps(out), 10, 5)


@pytest.fixture
def small(tmp_path, monkeypatch):
    """Two polls with one report each, and a smaller test."""
    monkeypatch.setattr(cg, "OUT", tmp_path)
    monkeypatch.setattr(cg, "LABELS", tmp_path / "labels.json")
    monkeypatch.setattr(cg, "RESULTS", tmp_path)
    monkeypatch.setattr(cg, "REAL", 2)
    monkeypatch.setattr(cg, "PLANTED", {"one_sided": 1, "vague": 1, "restating": 0})
    monkeypatch.setattr(cg, "poll_sets", lambda settings: {p: (None, TEXTS, "second") for p in ("p0", "p1")})

    def read(path, polls):
        report = FakeReport(sub(points=[CommonGround(point="Quiet rules.", response_ids=["r1", "r4"])]))
        report.poll_id = path.stem[:2]
        return report

    monkeypatch.setattr(cg, "read_report", read)
    for folder in cg.TEST_FOLDERS:
        (tmp_path / folder).mkdir(parents=True)
        for pid in ("p0", "p1"):
            (tmp_path / folder / f"{pid}_run1.json").write_text("{}")
    return tmp_path


def test_labels_come_first_and_the_judge_sees_neither_sides_nor_what_is_planted(small, capsys):
    fake = FakeJudge()
    assert cg.main(["test"], fake) == cg.main(["score"], fake) == 2 and not fake.requests
    assert cg.main(["items"], fake) == 0
    asked = len(fake.requests)
    assert cg.main(["items"], fake) == cg.main(["test"], fake) == 2 and len(fake.requests) == asked
    items = json.loads((small / "items.json").read_text(encoding="utf-8"))
    labels = {i["key"]: {"shared": not i["planted"], "specific": True, "new": True} for i in items}
    (small / "labels.json").write_text(json.dumps({k: {"shared": True} for k in labels}))
    assert cg.main(["test"], fake) == 2 and len(fake.requests) == asked  # a part is missing
    (small / "labels.json").write_text(json.dumps(labels))
    assert cg.main(["test"], fake) == 0
    asked_judge = [r["user"] for r in fake.requests[asked:]]
    assert asked_judge and not any(w in u for u in asked_judge for w in ("planted", "against", "one_sided"))
    result = json.loads((small / "comparison.json").read_text(encoding="utf-8"))
    assert result["planted_missed"] == 2 and result["result"] != "pass"
    done = len(fake.requests)
    assert cg.main(["dev"], fake) == cg.main(["score"], fake) == 2 and len(fake.requests) == done


def test_the_call_limit_holds(small, monkeypatch, capsys):
    monkeypatch.setattr(cg, "MAX_CALLS", 1)
    fake = FakeJudge()
    assert cg.main(["items"], fake) == 1
    assert len(fake.requests) == 1 and not (small / "items.json").exists()


def test_replay_never_pays_for_a_grouping_and_makes_a_new_draw(tmp_path):
    fake = FakeJudge()
    client = cg.ReplayClient(load_config().llm, fake, tmp_path / "saved", tmp_path / "new", 2)
    payload = {"provider": "fake", "schema_name": "PointsOutput", "user": "", "seed": 5}
    client._complete(payload)
    assert fake.requests[0]["seed"] == 2005
    with pytest.raises(LLMError, match="no saved answer"):
        client._complete({**payload, "schema_name": "StrongBaselineOutput"})
    assert len(fake.requests) == 1


def test_rows_of_keeps_a_cited_response_without_a_side():
    point = CommonGround(point="Quiet rules.", response_ids=["r1", "r4", "r6"])
    (row,) = rows_of(FakeReport(sub(points=[point])), TEXTS, "s")
    assert row["sides"] == {"r1": "for", "r4": "against", "r6": ""}
