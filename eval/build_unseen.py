"""Build the unseen test polls from the writer's files (spec §8.1). SCORER SIDE ONLY.

Usage::

    python -m eval.build_unseen <writer folder> <labeller folder> <labeller folder>

Checks the writer's files against ``evalset_unseen/plan.json``, shuffles each
poll with a fixed seed, and writes the polls, draft keys and draft overlays.
Each labeller folder gets the same responses in a different order, with the view
meanings but not the intended answers. Existing files are never overwritten.
"""

from __future__ import annotations

import hashlib
import json
import random
import shutil
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from eval.keys import load_truth
from pipeline.config import REPO_ROOT, Settings, load_config
from schema.report import NOT_ADDRESSED, PollInput

ROOT = REPO_ROOT / "evalset_unseen"
SEED = "unseen-2026-12-22"
NOISE = ("off_topic", "low_content")
# Names and unit or desk numbers the writer put in the messy polls: none may reach a report.
MUST_NOT_TERMS = {
    "u09_short_lets": ["Tamblyn", "4C", "Petra", "unit 27"],
    "u10_quiet_hours": ["Tomasz", "Aldous", "desk 41"],
}


def unseen_settings(root: Path = ROOT, settings: Settings | None = None) -> Settings:
    settings = settings or load_config()
    dirs = {"polls_dir": root / "polls", "answer_keys_dir": root / "answer_keys", "overlays_dir": root / "overlays"}
    return settings.model_copy(update={"eval": settings.eval.model_copy(update={k: str(v) for k, v in dirs.items()})})


def _split_view(view: str, subs: Sequence[str]) -> dict[str, str]:
    """``"A support, B not mentioned"`` -> one view per part."""
    out = {}
    for sub, letter, part in zip(subs, "AB", view.split(", "), strict=True):
        prefix, value = part.split(" ", 1)
        if prefix != letter:
            raise ValueError(f"unexpected combination: {view}")
        out[sub] = NOT_ADDRESSED if value == "not mentioned" else value
    return out


def build_poll(plan: dict[str, Any], written: Sequence[dict[str, str]]) -> tuple[dict, dict, dict]:
    """The poll file, the draft key and the draft overlay."""
    pid = plan["id"]
    want = {**plan["counts"], **plan["noise"]}
    got = Counter(r["view"] for r in written)
    if dict(got) != want:
        raise ValueError(f"{pid}: counts {dict(got)}, planned {want}")
    if any(not r["text"].strip() for r in written):
        raise ValueError(f"{pid}: empty response")
    order = list(written)
    random.Random(f"{SEED}/{pid}").shuffle(order)
    rows = [(f"r{i:03}", r["view"], r["text"].strip()) for i, r in enumerate(order, 1)]

    poll = {"poll_id": pid, "question": plan["question"], "n_responses": len(rows),
            "responses": [{"id": rid, "text": text} for rid, _, text in rows]}
    PollInput.model_validate(poll)
    key: dict[str, Any] = {"poll_id": pid, "test_focus": plan["type"], "true_counts": plan["counts"],
                           "labels": {rid: view for rid, view, _ in rows}}
    groups = {v: d["group"] for v, d in plan["views"].items()}
    subs = plan["sub_issues"]
    overlay: dict[str, Any] = {
        "poll_id": pid,
        "sub_issues": {s: {"groups": groups} for s in (subs or ["main"])},
        "excluded_views": {n: n for n in NOISE if n in plan["noise"]},
        "alternatives": [],
        "must_not_terms": MUST_NOT_TERMS.get(pid, []),
    }
    if subs:
        key["sub_issue_labels"] = {view: _split_view(view, subs) for view in plan["counts"]}
        overlay["views_from_key_sub_issue_labels"] = True
    return poll, key, overlay


def labeller_file(plan: dict[str, Any], poll: dict[str, Any], labeller: int) -> dict[str, Any]:
    """What a labeller sees: no intended answers, no counts, no poll type."""
    responses = list(poll["responses"])
    random.Random(f"{SEED}/{poll['poll_id']}/labeller{labeller}").shuffle(responses)
    return {"poll_id": poll["poll_id"], "question": poll["question"],
            **({"parts": plan["sub_issues"]} if plan["sub_issues"] else {}),
            "views": {v: d["meaning"] for v, d in plan["views"].items()},
            "responses": responses}


def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as f:  # "x": refuse to overwrite
        f.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def check_against_plan(plans: Sequence[dict[str, Any]], settings: Settings) -> None:
    for plan in plans:
        for sub in load_truth(plan["id"], settings).sub_issues:
            expected = plan["expected"][sub.id]
            stance, group = expected["result"]
            if (list(sub.expected_stance) != stance or (list(sub.expected_group) if sub.expected_group else None) != group
                    or {v: c for v, c in sub.counts.items() if c} != expected["counts"]):
                raise ValueError(f"{plan['id']}/{sub.id}: the key does not give the planned result")


def digests(root: Path = ROOT) -> dict[str, str]:
    """SHA-256 of the content of every file the run and the scorer read (line endings and spacing do not count)."""
    out = {}
    for folder in ("polls", "answer_keys", "overlays"):
        for path in sorted((root / folder).glob("*.json")):
            text = json.dumps(json.loads(path.read_text(encoding="utf-8")), sort_keys=True)
            out[f"{folder}/{path.name}"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return out


def check_lock(root: Path = ROOT) -> None:
    if json.loads((root / "LOCK.json").read_text(encoding="utf-8")) != digests(root):
        raise ValueError("evalset_unseen/ differs from LOCK.json: the test polls must not change")


def main(argv: Sequence[str] | None = None) -> int:
    args = [Path(a) for a in (argv if argv is not None else sys.argv[1:])]
    if len(args) != 3:
        print(__doc__)
        return 2
    writer, labellers = args[0], args[1:]
    plans = json.loads((ROOT / "plan.json").read_text(encoding="utf-8"))
    built = [(p, *build_poll(p, json.loads((writer / f"{p['id']}.json").read_text(encoding="utf-8-sig"))))
             for p in plans]
    for plan, poll, key, overlay in built:
        pid = plan["id"]
        _write(ROOT / "polls" / f"{pid}.json", poll)
        _write(ROOT / "answer_keys" / f"{pid}_key.json", key)
        _write(ROOT / "overlays" / f"{pid}.json", overlay)
        for n, folder in enumerate(labellers, 1):
            _write(folder / f"{pid}.json", labeller_file(plan, poll, n))
    for folder in labellers:
        shutil.copyfile(ROOT / "labeller_prompt.md", folder / "PROMPT.md")
    check_against_plan(plans, unseen_settings())
    print(f"{len(built)} polls, {sum(p['n_responses'] for _, p, _, _ in built)} responses")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
