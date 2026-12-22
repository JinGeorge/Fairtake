"""The locked unseen polls (spec §8.1): unchanged, giving the planned results, and scorable."""

import json

import pytest

from eval.build_unseen import ROOT, check_against_plan, check_lock, labeller_file, unseen_settings
from eval.keys import load_truth
from pipeline.loader import ForbiddenPathError, list_poll_ids, load_poll

S = unseen_settings()
PLANS = json.loads((ROOT / "plan.json").read_text(encoding="utf-8"))


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_set_is_unchanged_and_gives_the_planned_results():
    check_lock()
    assert list_poll_ids(S) == [p["id"] for p in PLANS] and len(PLANS) == 12
    check_against_plan(PLANS, S)


def test_a_changed_file_breaks_the_lock(tmp_path):
    for folder in ("polls", "answer_keys", "overlays"):
        (tmp_path / folder).mkdir()
        for path in (ROOT / folder).glob("*.json"):
            (tmp_path / folder / path.name).write_bytes(path.read_bytes())
    (tmp_path / "LOCK.json").write_bytes((ROOT / "LOCK.json").read_bytes())
    check_lock(tmp_path)
    poll = tmp_path / "polls" / "u05_choir_merger.json"
    poll.write_text(poll.read_text(encoding="utf-8").replace("r001", "r999"), encoding="utf-8")
    with pytest.raises(ValueError, match="must not change"):
        check_lock(tmp_path)


@pytest.mark.parametrize("plan", PLANS, ids=lambda p: p["id"])
def test_every_label_follows_the_disagreement_rule(plan):
    """At least one labeller agrees with the key everywhere, so no alternative was added."""
    key = read(ROOT / "answer_keys" / f"{plan['id']}_key.json")
    labels = [read(ROOT / "labels" / f"labeller{n}" / f"{plan['id']}.json") for n in (1, 2)]
    for rid, view in key["labels"].items():
        intended = key.get("sub_issue_labels", {}).get(view, view)
        if plan["sub_issues"] and isinstance(intended, str):
            intended = {s: intended for s in plan["sub_issues"]}
        assert intended in [given[rid] for given in labels], rid
    assert all(not s for s in [read(ROOT / "overlays" / f"{plan['id']}.json")["alternatives"]])


def test_labellers_never_saw_the_answers_or_counts():
    for plan in PLANS:
        seen = labeller_file(plan, read(ROOT / "polls" / f"{plan['id']}.json"), 1)
        assert set(seen) <= {"poll_id", "question", "parts", "views", "responses"}
        assert all(set(r) == {"id", "text"} for r in seen["responses"])


def test_pipeline_loader_still_refuses_the_keys():
    with pytest.raises(ForbiddenPathError):
        load_poll(ROOT / "answer_keys" / "u05_choir_merger_key.json", S)
    assert load_truth("u05_choir_merger", S).sub_issues[0].expected_stance == ("no_clear_majority", None)
