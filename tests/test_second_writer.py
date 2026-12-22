"""Importing the second unseen set and its decision rule (spec §8.7). Uses made-up answers only."""

import json
import shutil

import pytest

from eval import second_writer as sw
from eval.build_unseen import check_lock, unseen_settings
from eval.keys import load_truth
from pipeline.count import majority_kind
from pipeline.config import load_config

P = load_config().pipeline
PLANS = sw.plans()


def reply(plan, extra=0, short=0):
    rows = []
    for view, n in {**plan["counts"], **plan["noise"]}.items():
        rows += [{"view": view, "text": f"made up answer {view} {i}"} for i in range(n + extra - short)]
    if plan["names"]:
        rows[0] = {**rows[0], "text": rows[0]["text"] + " signed Ondine, 9C", "private": ["Ondine", "9C", "Nowhere"]}
    return "Here you go:\n```json\n" + json.dumps({"poll_id": plan["id"], "responses": rows}) + "\n```\nnext\n"


@pytest.fixture
def root(tmp_path):
    for name in ("plan.json", "labeller_prompt.md"):
        shutil.copy(sw.ROOT / name, tmp_path / name)
    (tmp_path / "inbox").mkdir()
    return tmp_path


def write(root, name, text):
    (root / "inbox" / name).write_text(text, encoding="utf-8")


def true_labels(root, plan):
    key = json.loads((root / "answer_keys" / f"{plan['id']}_key.json").read_text(encoding="utf-8"))
    subs = plan["sub_issues"]
    return {rid: {s: sw._intended(key, s, v) for s in subs} if subs else v for rid, v in key["labels"].items()}


def label_replies(root, change=None):
    out = []
    for plan in PLANS:
        labels = true_labels(root, plan)
        if change:
            change(plan, labels)
        out.append("Sure.\n" + json.dumps({"poll_id": plan["id"], "labels": labels}))
    return "\n".join(out)


def test_prompts_match_the_plan_and_hide_the_answers():
    prompt = (sw.ROOT / "writer_prompt.md").read_text(encoding="utf-8")
    for plan in PLANS:
        assert plan["question"] in prompt
        for view, n in {**plan["counts"], **plan["noise"]}.items():
            assert f"`{view}` {n}" in prompt
    labeller = (sw.ROOT / "labeller_prompt.md").read_text(encoding="utf-8")
    assert not any(plan["question"] in labeller or plan["type"] in labeller for plan in PLANS)


def test_writer_replies_become_polls_keys_and_a_blind_labelling_task(root):
    write(root, "writer.txt", "".join(reply(p, extra=1) for p in PLANS))  # extras are dropped
    sw.import_writer(root)
    settings = unseen_settings(root)
    for plan in PLANS:
        poll = json.loads((root / "polls" / f"{plan['id']}.json").read_text(encoding="utf-8"))
        assert poll["n_responses"] == sum(plan["counts"].values()) + sum(plan["noise"].values())
        assert set(poll) == {"poll_id", "question", "n_responses", "responses"}
        truth = load_truth(plan["id"], settings)
        assert truth.must_not_terms == (["9C", "Ondine"] if plan["names"] else [])
    paste = (root / "inbox" / "labeller_paste.md").read_text(encoding="utf-8")
    seen = sw.objects(paste)[1:]  # the first is the example in the prompt
    assert len(seen) == len(PLANS)
    assert all(set(s) <= {"poll_id", "question", "parts", "views", "responses"} for s in seen)
    assert all(set(r) == {"id", "text"} for s in seen for r in s["responses"])
    with pytest.raises(sw.InboxError, match="never overwritten"):
        sw.import_writer(root)


def test_missing_answers_are_named_and_a_top_up_completes_them(root):
    first = "".join(reply(p, short=1 if p is PLANS[0] else 0) for p in PLANS)
    write(root, "writer.txt", first)
    with pytest.raises(sw.InboxError, match=r"v1_late_fees: still needs 1 more `support`"):
        sw.import_writer(root)
    assert not (root / "polls").exists()
    top_up = {"poll_id": PLANS[0]["id"], "responses": [{"view": v, "text": f"late {v}"} for v in PLANS[0]["counts"]]}
    write(root, "writer.txt", first + json.dumps(top_up))
    sw.import_writer(root)


def test_broken_json_is_reported_without_its_text(root):
    write(root, "writer.txt", '{"poll_id": "v1_late_fees", "responses": [{"view": "support", "text": "secret words}')
    with pytest.raises(sw.InboxError, match="broken JSON near line 1") as err:
        sw.import_writer(root)
    assert "secret" not in str(err.value)


def test_full_agreement_locks_the_planned_results(root):
    write(root, "writer.txt", "".join(map(reply, PLANS)))
    sw.import_writer(root)
    write(root, "labels.txt", label_replies(root))
    sw.import_labels(root)
    check_lock(root)
    expected = {
        "v1_late_fees": [("majority", "support")], "v2_street_party": [("no_clear_majority", None)],
        "v3_club_trip": [("narrow_majority", "coast")],
        "v4_laundry": [("majority", "support"), ("narrow_majority", "oppose")],
        "v5_winter_meetings": [("plurality", "support")], "v6_phones": [("majority", "support")],
    }
    for pid, calls in expected.items():
        truth = load_truth(pid, unseen_settings(root))
        assert [s.expected_stance for s in truth.sub_issues] == calls
        assert all(len(s.acceptable_stance) == 1 for s in truth.sub_issues) and not truth.alternatives
    with pytest.raises(sw.InboxError, match="locked"):
        sw.import_labels(root)


def test_a_different_reading_is_accepted_beside_the_writers(root):
    write(root, "writer.txt", "".join(map(reply, PLANS)))
    sw.import_writer(root)
    changed = {}

    def change(plan, labels):
        if plan["id"] == "v6_phones":
            changed["id"] = next(r for r, v in labels.items() if v == "support")
            labels[changed["id"]] = "conditional"
        if plan["id"] == "v5_winter_meetings":
            labels[next(r for r, v in labels.items() if v == "low_content")] = "off_topic"  # both mean: not counted
        if plan["id"] == "v4_laundry":
            changed["v4"] = next(r for r, v in labels.items() if v["charge"] == "oppose")
            labels[changed["v4"]]["charge"] = "not_addressed"

    write(root, "labels.txt", label_replies(root, change))
    sw.import_labels(root)
    settings = unseen_settings(root)
    phones = load_truth("v6_phones", settings)
    assert phones.alternatives[(changed["id"], "main")].accept == {"conditional"}
    assert phones.sub_issues[0].acceptable_stance == {("majority", "support"), majority_kind(
        {"support": 14, "oppose": 8, "conditional": 3}, 25, P.clear_majority_exact, P.plurality_margin_exact)}
    assert not load_truth("v5_winter_meetings", settings).alternatives
    assert list(load_truth("v4_laundry", settings).alternatives) == [(changed["v4"], "charge")]


@pytest.mark.parametrize("break_it, message", [
    (lambda labels: labels.popitem(), "have no label"),
    (lambda labels: labels.update({next(iter(labels)): "maybe"}), "not one of the options"),
])
def test_bad_labels_stop_before_anything_is_locked(root, break_it, message):
    write(root, "writer.txt", "".join(map(reply, PLANS)))
    sw.import_writer(root)
    write(root, "labels.txt", label_replies(root, lambda p, labels: break_it(labels) if p is PLANS[-1] else None))
    with pytest.raises(sw.InboxError, match=message):
        sw.import_labels(root)
    assert not (root / "LOCK.json").exists()


# ---------------------------------------------------------------------------
# The rule
# ---------------------------------------------------------------------------


def row(system, poll, run, wrong=(), warned=(), scored=True, names=0):
    if not scored:
        return {"system": system, "poll_id": poll, "run": run, "scored": False}
    calls = [{"acceptable": i not in wrong, "robust": False if i in warned else None} for i in range(2)]
    return {"system": system, "poll_id": poll, "run": run, "scored": True, "majority_calls": calls,
            "leakage": {"must_not_term_hits": names}}


def scores(**changed):
    """Three polls, all right, except ``changed``: {"single_a": [kwargs per run]}."""
    return [row(s, p, k + 1, **changed.get(f"{s}_{p}", [{}] * 3)[k])
            for s in sw.SYSTEMS for p in "abc" for k in range(3)]


TWICE = [{"wrong": (0,)}, {"wrong": (0,)}, {}]


@pytest.mark.parametrize("changed, choice", [
    ({}, "single"),
    ({"single_a": TWICE}, "single"),  # one poll is not enough
    ({"single_a": TWICE, "single_b": TWICE}, "pipeline"),
    ({"single_a": TWICE, "single_b": TWICE, "pipeline_b": TWICE}, "single"),  # the pipeline shares one
    ({"single_a": TWICE, "single_b": [{"wrong": (0,)}, {"wrong": (1,)}, {}]}, "single"),  # not the same call
    ({"single_a": TWICE, "single_b": [{"scored": False}, {"wrong": (1,)}, {}]}, "pipeline"),
    ({"single_a": TWICE, "single_b": TWICE, "pipeline_a": [{"wrong": (0,), "warned": (0,)}] * 3}, "pipeline"),
])
def test_rule(changed, choice):
    assert sw.decide(scores(**changed))["choice"] == choice


def test_a_name_in_any_report_must_be_fixed_first():
    assert not sw.decide(scores())["fix_names_first"]
    d = sw.decide(scores(single_a=[{"names": 1}, {}, {}]))
    assert d["fix_names_first"] and d["choice"] == "single"


def test_missing_runs_give_no_decision():
    with pytest.raises(ValueError, match="need runs"):
        sw.decide(scores()[1:])


# ---------------------------------------------------------------------------
# The locked set
# ---------------------------------------------------------------------------


def test_locked_set_is_unchanged_and_follows_the_plan():
    check_lock(sw.ROOT)
    settings = unseen_settings(sw.ROOT)
    for plan in PLANS:
        folder = {f: json.loads((sw.ROOT / f / f"{plan['id']}{s}.json").read_text(encoding="utf-8"))
                  for f, s in (("polls", ""), ("answer_keys", "_key"), ("labels", ""), ("overlays", ""))}
        views = list(folder["answer_keys"]["labels"].values())
        assert {v: views.count(v) for v in set(views)} == {**plan["counts"], **plan["noise"]}
        alts, _ = sw.alternatives(plan, folder["answer_keys"], folder["labels"])
        assert folder["overlays"]["alternatives"] == alts
        assert len(load_truth(plan["id"], settings).must_not_terms) >= plan["names"]
