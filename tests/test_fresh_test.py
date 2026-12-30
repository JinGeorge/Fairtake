"""The fresh locked set (spec §26). Made-up answers and a fake model only; no network."""

import json
import re
import shutil

import pytest

from eval import fresh_test as ft
from eval import second_writer as sw
from eval.build_unseen import check_lock, unseen_settings
from eval.keys import load_truth
from pipeline import call3_write
from pipeline.config import load_config
from pipeline.llm import Completion
from pipeline.loader import ForbiddenPathError, load_poll

PLANS = sw.plans(ft.ROOT)
RESPONSE = re.compile(r'<response id="([^"]+)">(.*?)</response>', re.S)
CALLS = {
    "w1_tool_library": [("majority", "support")], "w2_early_training": [("no_clear_majority", None)],
    "w3_school_street": [("plurality", "support")],
    "w4_sailing_club": [("majority", "support"), ("narrow_majority", "oppose")],
    "w5_office_charity": [("no_clear_majority", None)], "w6_bike_shed": [("majority", "support")],
}


def replies(change=None):
    out = []
    for p in PLANS:
        rows = [{"view": v, "text": f"answer {v} number {i} for {p['id']}"}
                for v, n in {**p["counts"], **p["noise"]}.items() for i in range(n)]
        for cid, c in p["concerns"].items():
            for view, n in c["least"].items():
                for r in [r for r in rows if r["view"] == view][:n]:
                    r.setdefault("shares", []).append(cid)
        rows[0]["hard"] = True
        if p["names"]:
            rows[1] |= {"text": rows[1]["text"] + " signed Ondine", "private": ["Ondine"]}
        if change:
            change(p, rows)
        out.append(json.dumps({"poll_id": p["id"], "responses": rows}))
    return "\nnext\n".join(out)


@pytest.fixture
def root(tmp_path):
    for name in ("plan.json", "labeller_prompt.md"):
        shutil.copy(ft.ROOT / name, tmp_path / name)
    (tmp_path / "inbox").mkdir()
    return tmp_path


def imported(root, change=None):
    (root / "inbox" / "writer.txt").write_text(replies(change), encoding="utf-8")
    return ft.import_writer(root)


def key_of(root, pid):
    return json.loads((root / "answer_keys" / f"{pid}_key.json").read_text(encoding="utf-8"))


def locked(root, other=()):
    """Labels that agree with the writer, except for the (poll, view) pairs in ``other``."""
    imported(root)
    out = []
    for p in PLANS:
        key, labels = key_of(root, p["id"]), {}
        for rid, view in key["labels"].items():
            subs = p["sub_issues"]
            labels[rid] = {s: sw._intended(key, s, view) for s in subs} if subs else view
        for pid, given in other:
            if pid == p["id"]:
                labels[key["hard"][0]] = given
        out.append({"poll_id": p["id"], "labels": labels})
    (root / "inbox" / "labels.txt").write_text(json.dumps(out), encoding="utf-8")
    return ft.import_labels(root)


def test_the_prompt_file_matches_the_plan():
    prompt = (ft.ROOT / "writer_prompt.md").read_text(encoding="utf-8")
    assert prompt == ft.writer_prompt(PLANS)
    for p in PLANS:
        assert p["question"] in prompt
        assert all(f"`{v}` {n}" in prompt for v, n in {**p["counts"], **p["noise"]}.items())
        assert p["type"] not in prompt


def test_the_plan_gives_the_intended_results(root):
    notes = locked(root)
    check_lock(root)
    for pid, calls in CALLS.items():
        assert [s.expected_stance for s in load_truth(pid, unseen_settings(root)).sub_issues] == calls
    assert notes[-1] == "of 6 answers marked hard, 0 were read differently"
    assert key_of(root, "w2_early_training")["shared_concerns"].keys() == {"getting_there", "crowded_lanes"}
    with pytest.raises(sw.InboxError, match="locked"):
        ft.import_labels(root)


def test_a_different_reading_by_the_labeller_is_accepted_too(root):
    notes = locked(root, [("w1_tool_library", "conditional")])
    [alt] = json.loads((root / "overlays" / "w1_tool_library.json").read_text(encoding="utf-8"))["alternatives"]
    assert alt["accept"] == ["conditional"] and "A second model" in alt["reason"]
    assert notes[-1] == "of 6 answers marked hard, 1 were read differently"


def drop_marks(p, rows):
    if p["id"] == "w2_early_training":
        [r.pop("shares", None) for r in rows if r["view"] == "oppose"]


def unknown_mark(p, rows):
    rows[-1]["shares"] = ["other"]


def repeat(p, rows):
    rows[2]["text"] = rows[3]["text"]


@pytest.mark.parametrize("change, message", [
    (drop_marks, "`getting_there` needs 4 more `oppose`"), (unknown_mark, "unknown shared concern"),
    (repeat, "appears twice"), (lambda p, rows: rows.pop(), "still needs 1 more"),
    (lambda p, rows: rows[0].update(view="maybe"), "unknown view"),
])
def test_faulty_replies_are_refused_without_showing_an_answer(root, change, message):
    with pytest.raises(sw.InboxError, match=message) as err:
        imported(root, change)
    assert "answer support number" not in str(err.value) and not (root / "polls").exists()


def test_the_labelling_page_and_the_polls_give_nothing_away(root):
    imported(root)
    page = (root / "inbox" / "label.html").read_text(encoding="utf-8")
    shown = json.loads(re.search(r"const POLLS = (.*);\n", page).group(1))
    assert len(shown) == len(PLANS)
    assert all(set(s) <= {"poll_id", "question", "parts", "views", "responses"} for s in shown)
    assert all(set(r) == {"id", "text"} for s in shown for r in s["responses"])
    assert not any(word in page for word in ("shared_concerns", '"hard"', '"shares"', "private"))
    poll = json.loads((root / "polls" / "w1_tool_library.json").read_text(encoding="utf-8"))
    assert all(set(r) == {"id", "text"} for r in poll["responses"])
    with pytest.raises(ForbiddenPathError):
        load_poll(root / "answer_keys" / "w1_tool_library_key.json", unseen_settings(root))


def test_an_answer_cannot_break_out_of_the_page():
    assert "</script><b>" not in ft.render([{"poll_id": "p", "responses": [{"id": "r", "text": "</script><b>"}]}])


# --- verdict ---------------------------------------------------------------------------------------------------------

GOOD = {"ids": ["r1", "r2", "r3"], "useful": True}
CONCERNS = {"p1": {"a": ["r1", "r2", "r3"]}, "p2": {"b": ["r1", "r2", "r3"], "c": ["r7", "r8", "r9"]}}


def judged(**changes):
    scores = [{"poll_id": p, "run": r, "scored": True, "minority_recall": 1.0, "leakage": {"total": 0},
               "majority_calls": [{"acceptable": True, "robust": None}]} for p in ("p1", "p2") for r in ft.RUNS]
    new = {f"{p}|{r}": [dict(GOOD)] for p in ("p1", "p2") for r in ft.RUNS}
    old = {job: [] for job in new}
    args = {"scores": scores, "points": {"new": new, "old": old}, "concerns": CONCERNS, "summaries": {"passed": True},
            "replaced": []}
    return args | changes


def test_a_good_run_passes():
    result = ft.verdict(**judged())
    assert result["passed"] and result["lines"]["planted_concerns"]["value"] == {"p1/a": 3, "p2/b": 3, "p2/c": 0}


def test_each_line_can_fail_the_run():
    def failing(**changes):
        result = ft.verdict(**judged(**changes))
        assert not result["passed"]
        return [name for name, line in result["lines"].items() if not line["passed"]]

    wrong = judged()["scores"]
    for s in wrong[:2] + wrong[3:5]:
        s["majority_calls"][0]["acceptable"] = False
    assert failing(scores=wrong) == ["majority_calls"]
    leak = judged()["scores"]
    leak[0]["leakage"]["total"] = 1
    assert failing(scores=leak) == ["leakage"]
    low = judged()["scores"]
    low[0]["minority_recall"] = 0.5
    assert failing(scores=low) == ["minority_recall"]
    same = judged()["points"]
    assert failing(points={**same, "old": same["new"]}) == ["useful_reports"]
    assert failing(concerns={"p1": {"a": ["r1", "r2", "r3"], "b": ["r9"]}}) == ["planted_concerns"]
    assert failing(summaries={"passed": False}) == ["summaries"]
    assert failing(replaced=["a", "b", "c"]) == ["replaced_summaries"]


@pytest.mark.parametrize("point, found", [
    (GOOD, True), ({**GOOD, "useful": False}, False), ({**GOOD, "ids": ["r1", "r2", "r9"]}, False),
    ({**GOOD, "ids": ["r1", "r2", "r3", "x1", "x2", "x3"]}, True),
    ({**GOOD, "ids": ["r1", "r2", "r3", "x1", "x2", "x3", "x4"]}, False),
])
def test_when_a_planted_concern_counts_as_found(point, found):
    assert ft.concern_found([point], ["r1", "r2", "r3", "r4"]) is found


# --- run and score ---------------------------------------------------------------------------------------------------


class FakeModel:
    """Reads the view off the made-up answer, and says yes to every judge question."""

    provider = "fake"

    def __init__(self):
        self.requests = []

    def complete(self, **kw):
        self.requests.append(kw)
        return Completion(json.dumps(getattr(self, "_" + kw["schema_name"])(kw)), 10, 5)

    def _StrongBaselineOutput(self, kw):
        members, bad = {}, []
        for rid, text in RESPONSE.findall(kw["user"]):
            view = re.search(r"answer (.*) number", text).group(1)
            members.setdefault(view.split(", ")[0].removeprefix("A "), []).append(rid) if view not in sw.EXCLUSIONS else bad.append((rid, view))
        silent = members.pop("not mentioned", [])
        groups = {"support": "for", "oppose": "against", "conditional": "conditional"}
        return {"exclusions": [{"id": r, "reason": v} for r, v in bad], "sub_issues": [{
            "id": "main", "description": "the plan", "question_type": "stance", "not_addressed_ids": silent,
            "themes": [{"id": v, "label": f"View {v}", "group": groups.get(v), "definition": f"Holds {v}", "summary": "x",
                        "response_ids": ids} for v, ids in members.items()]}]}

    def _FoundNames(self, kw):
        return {"names": []}

    def _WriteWire(self, kw):
        subs = re.findall(r"### Stance `([a-z0-9_]+)`", kw["user"])
        ids = [re.search(r'id="([^"]+)"', part).group(1) for part in kw["user"].split("### Stance")[1:]]
        points = [] if "Finding common ground" not in kw["system"] else [
            {"sub_issue": "main", "point": "Everyone wants clear notice.", "ids": ids}]
        return {"summaries": [{"sub_issue": "main", "stance": s, "summary": "Varied reasons were given."} for s in subs],
                "common_ground": points}

    def _PrivacyOutput(self, kw):
        return {"flagged": []}

    def _views(self, kw):
        return re.findall(r"## View `(v\d+)`", kw["user"])

    def _PointsOutput(self, kw):
        blocks = kw["user"].split("## Point `")[1:]
        return {"answers": [{"point_id": b.split("`")[0], "supporting_ids": re.findall(r'id="([^"]+)"', b),
                             "specific": True, "new": True, "reason": ""} for b in blocks]}

    def _ReasonsOutput(self, kw):
        topic = kw["user"].splitlines()[0]  # differs per poll, as real summaries do
        blocks = kw["user"].split("## View `")[1:]
        return {"views": [{"view": b.split("`")[0], "reasons": [
            {"reason": f"Some people say so about {topic}.", "response_ids": re.findall(r'id="([^"]+)"', b)[:2]}]} for b in blocks]}

    def _SplitOutput(self, kw):
        return {"views": [{"view": v, "claims": ["They say so."]} for v in self._views(kw)]}

    def _items(self, kw):
        return re.findall(r"^- `([a-z]\d+)`", kw["user"], re.M)

    def _FaithfulnessOutput(self, kw):
        ids = re.findall(r'id="([^"]+)"', kw["user"])
        return {"answers": [{"claim_id": i, "supported": True, "response_ids": ids, "reason": ""} for i in self._items(kw)]}

    def _StatedOutput(self, kw):
        return {"answers": [{"reason_id": i, "stated": True, "quote": "Varied reasons"} for i in self._items(kw)]}


@pytest.fixture
def ready(root, tmp_path, monkeypatch):
    locked(root)
    monkeypatch.setattr(ft, "ROOT", root)
    monkeypatch.setattr(ft, "OUT", tmp_path / "out")
    monkeypatch.setattr(ft, "committed", lambda: True)
    return root


def test_run_and_score_from_start_to_end(ready, capsys):
    fake, before = FakeModel(), call3_write.load_prompt
    assert ft.main(["run"], fake) == 0
    assert call3_write.load_prompt is before
    kinds = [r["schema_name"] for r in fake.requests]
    assert kinds.count("StrongBaselineOutput") == kinds.count("FoundNames") == 18  # the old prompt reuses them
    assert kinds.count("WriteWire") == 36
    assert ft.main(["score"], fake) == 0
    result = json.loads((ft.OUT / "result.json").read_text(encoding="utf-8"))
    assert result["lines"]["useful_reports"]["value"]["old"] == 0 < result["lines"]["useful_reports"]["value"]["new"]
    assert result["lines"]["summaries"]["passed"] and result["lines"]["leakage"]["value"] == 0
    judge = [r["user"] for r in fake.requests if r["schema_name"] == "PointsOutput"]
    assert judge and not any(w in u for u in judge for w in ("shared_concerns", "hard", "planted"))
    n = len(fake.requests)
    assert n <= ft.MAX_CALLS
    assert ft.main(["score"], fake) == ft.main(["run"], fake) == 1 and len(fake.requests) == n
    assert "number 3" not in capsys.readouterr().out


def test_the_run_needs_a_locked_unchanged_and_committed_set(ready, monkeypatch, capsys):
    fake = FakeModel()
    monkeypatch.setattr(ft, "committed", lambda: False)
    assert ft.main(["run"], fake) == 1
    monkeypatch.setattr(ft, "committed", lambda: True)
    path = ready / "polls" / "w5_office_charity.json"
    path.write_text(path.read_text(encoding="utf-8").replace("number 3", "number 33"), encoding="utf-8")
    assert ft.main(["run"], fake) == 1 and "must not change" in capsys.readouterr().err
    (ready / "LOCK.json").unlink()
    assert ft.main(["score"], fake) == 1 and not fake.requests


def test_the_call_limit_holds(ready, monkeypatch, capsys):
    monkeypatch.setattr(ft, "MAX_CALLS", 7)
    fake = FakeModel()
    assert ft.main(["run"], fake) == 1 and len(fake.requests) == 7


def test_the_old_prompt_is_the_one_before_item_6():
    old = ft.OLD_PROMPT.read_text(encoding="utf-8")
    assert "Finding common ground" not in old and "$" not in old and "common_ground" in old
    assert load_config().pipeline.min_group == ft.MIN_MARKED
