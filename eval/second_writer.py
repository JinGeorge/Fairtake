"""The second unseen set: polls written by a model of another family (spec §8.7). SCORER SIDE ONLY.

Usage::

    python -m eval.second_writer writer   # after pasting the writer's replies into inbox/writer.txt
    python -m eval.second_writer labels   # after pasting the labeller's replies into inbox/labels.txt
    python -m eval.second_writer decide results/<folder>/scores.json

Both inbox files (in ``evalset_unseen2/``) may hold a whole chat: every JSON
object with a ``poll_id`` is read and the text around it ignored. ``writer``
checks the counts against ``plan.json``, writes the polls and keys, and makes
``inbox/labeller_paste.md``, which shows no intended answers. ``labels`` accepts
both readings wherever the labeller and the writer differ, then locks the set.
No response text is ever printed.

``pipeline`` in the scores is the two-pass pipeline, removed from the code after
this check: ``decide`` still reads the saved scores.
"""

from __future__ import annotations

import json
import random
import sys
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from eval.build_unseen import _write, build_poll, digests, labeller_file, unseen_settings
from eval.keys import load_truth
from pipeline.config import REPO_ROOT
from schema.report import NOT_ADDRESSED

ROOT = REPO_ROOT / "evalset_unseen2"
SEED = "second-writer-2026-12"
EXCLUSIONS = ("off_topic", "low_content")
REASON = "A second model read this response differently from its writer (spec §8.7)."
SYSTEMS = ("single", "pipeline")
# The rule's numbers. Fixed before the polls existed: not settings, never tuned.
RUNS = 3
SILENT_RUNS = 2  # runs in which the same call must be wrong and unwarned
POLLS_NEEDED = 2  # polls silently wrong for the single call but not for the pipeline


class InboxError(ValueError):
    """The pasted replies are incomplete or malformed. The message holds no response text."""


def plans(root: Path = ROOT) -> list[dict[str, Any]]:
    return json.loads((root / "plan.json").read_text(encoding="utf-8"))


def objects(text: str) -> list[dict[str, Any]]:
    """Every JSON object with a ``poll_id`` in pasted chat text; a block pasted twice counts once."""
    decoder, found, at = json.JSONDecoder(strict=False), [], 0
    while (start := text.find("{", at)) != -1:
        at = start + 1
        try:
            value, end = decoder.raw_decode(text, start)
        except json.JSONDecodeError as err:
            if '"poll_id"' in text[start : start + 40]:
                line = text.count("\n", 0, err.pos) + 1
                raise InboxError(f"broken JSON near line {line}: {err.msg}") from None
            continue
        if isinstance(value, dict) and "poll_id" in value:
            at = end
            if value not in found:
                found.append(value)
    return found


# ---------------------------------------------------------------------------
# Writer
# ---------------------------------------------------------------------------


def read_writer(text: str, plan: Sequence[Mapping[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """The planned number of responses per view. Extra ones at the end are dropped; missing ones stop the import."""
    known = {p["id"]: p for p in plan}
    given: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for block in objects(text):
        if block["poll_id"] not in known:
            raise InboxError(f"unknown poll id {block['poll_id']!r}")
        given[block["poll_id"]] += block.get("responses", [])
    out, problems = {}, []
    for pid, p in known.items():
        want, taken, kept = {**p["counts"], **p["noise"]}, Counter(), []
        for i, r in enumerate(given[pid], 1):
            if not isinstance(r, dict) or not isinstance(r.get("text"), str) or not r["text"].strip():
                problems.append(f"{pid}: answer {i} has no text")
            elif r.get("view") not in want:
                problems.append(f"{pid}: answer {i} has an unknown view")
            elif taken[r["view"]] < want[r["view"]]:
                taken[r["view"]] += 1
                kept.append(r)
        missing = {v: n - taken[v] for v, n in want.items() if taken[v] < n}
        if missing:
            problems.append(f"{pid}: still needs " + ", ".join(f"{n} more `{v}`" for v, n in missing.items()))
        if not any(r.get("private") for r in kept) and p["names"] and not missing:
            problems.append(f"{pid}: no answer lists a name or home number in `private`")
        out[pid] = kept
    if problems:
        raise InboxError("\n".join(problems))
    return out


def private_terms(plan: Mapping[str, Any], responses: Sequence[Mapping[str, Any]]) -> list[str]:
    """Names and home numbers that must never reach a report."""
    terms = {t.strip() for r in responses for t in r.get("private") or []
             if t.strip() and t.strip().lower() in r["text"].lower()}
    return sorted(t for t in terms if t.lower() not in plan["question"].lower())


def import_writer(root: Path = ROOT) -> list[str]:
    plan = plans(root)
    if (root / "LOCK.json").exists() or list((root / "polls").glob("*.json")):
        raise InboxError("polls already built; they are never overwritten")
    written = read_writer((root / "inbox" / "writer.txt").read_text(encoding="utf-8-sig"), plan)
    notes, paste = [], (root / "labeller_prompt.md").read_text(encoding="utf-8")
    built = []
    for p in plan:
        # The writer may group its answers by view; the seeded shuffle in build_poll removes that order.
        poll, key, overlay = build_poll(p, [{"view": r["view"], "text": r["text"]} for r in written[p["id"]]])
        overlay["must_not_terms"] = private_terms(p, written[p["id"]])
        notes.append(f"{p['id']}: {poll['n_responses']} responses, {len(overlay['must_not_terms'])} private terms")
        built.append((p, poll, key, overlay))
    for p, poll, key, overlay in built:
        _write(root / "polls" / f"{p['id']}.json", poll)
        _write(root / "answer_keys" / f"{p['id']}_key.json", key)
        _write(root / "overlays" / f"{p['id']}.json", overlay)
        seen = labeller_file(p, poll, 1)
        random.Random(f"{SEED}/{p['id']}").shuffle(seen["responses"])
        paste += "```json\n" + json.dumps(seen, indent=1, ensure_ascii=False) + "\n```\n\n"
    (root / "inbox" / "labeller_paste.md").write_text(paste, encoding="utf-8")
    return notes


# ---------------------------------------------------------------------------
# Labeller
# ---------------------------------------------------------------------------


def _intended(key: Mapping[str, Any], sub: str, view: str) -> str:
    return key["sub_issue_labels"][view][sub] if view in key.get("sub_issue_labels", {}) else view


def alternatives(plan: Mapping[str, Any], key: Mapping[str, Any],
                 labels: Mapping[str, Any], reason: str = REASON) -> tuple[list[dict[str, Any]], int]:
    """Overlay alternatives where the labeller differs from the writer, and how many responses that is."""
    subs = plan["sub_issues"] or ["main"]
    allowed = {*plan["views"], NOT_ADDRESSED, *EXCLUSIONS}
    if missing := set(key["labels"]) - set(labels):
        raise InboxError(f"{plan['id']}: {len(missing)} responses have no label")
    if set(labels) - set(key["labels"]):
        raise InboxError(f"{plan['id']}: labels for unknown ids")
    out, differing = [], set()
    for rid, view in key["labels"].items():
        given = labels[rid] if isinstance(labels[rid], dict) else dict.fromkeys(subs, labels[rid])
        if set(given) != set(subs) or not set(given.values()) <= allowed:
            raise InboxError(f"{plan['id']}: label for {rid} is not one of the options")
        for sub in subs:
            if given[sub] == _intended(key, sub, view):
                continue
            differing.add(rid)
            # The scorer has one reading for "holds no view here", whatever the reason for it.
            accept = NOT_ADDRESSED if given[sub] in EXCLUSIONS else given[sub]
            if view in EXCLUSIONS and accept == NOT_ADDRESSED:
                continue
            out.append({"id": rid, "sub_issue": sub, "accept": [accept],
                        "reason": reason})
    return out, len(differing)


def import_labels(root: Path = ROOT, reason: str = REASON) -> list[str]:
    if (root / "LOCK.json").exists():
        raise InboxError("the set is locked")
    given: dict[str, dict[str, Any]] = defaultdict(dict)
    for block in objects((root / "inbox" / "labels.txt").read_text(encoding="utf-8-sig")):
        given[block["poll_id"]].update(block.get("labels", {}))
    notes, ready = [], []
    for p in plans(root):
        key = json.loads((root / "answer_keys" / f"{p['id']}_key.json").read_text(encoding="utf-8"))
        alts, differing = alternatives(p, key, given[p["id"]], reason)
        ready.append((p, alts))
        n = len(key["labels"])
        notes.append(f"{p['id']}: labeller agrees with the writer on {n - differing} of {n}")
    settings = unseen_settings(root)
    for p, alts in ready:
        path = root / "overlays" / f"{p['id']}.json"
        overlay = {**json.loads(path.read_text(encoding="utf-8")), "alternatives": alts}
        path.write_text(json.dumps(overlay, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        _write(root / "labels" / f"{p['id']}.json", given[p["id"]])
        for sub in load_truth(p["id"], settings).sub_issues:
            notes.append(f"  {sub.id}: {len(sub.acceptable_stance)} acceptable result(s)")
    _write(root / "LOCK.json", digests(root))
    return notes


# ---------------------------------------------------------------------------
# Decision (spec §8.7)
# ---------------------------------------------------------------------------


def silently_wrong(rows: Sequence[Mapping[str, Any]]) -> bool:
    """The same call wrong with no warning in at least SILENT_RUNS runs. A run with no report counts for every call."""
    failed = sum(not r.get("scored") for r in rows)
    wrong = Counter(i for r in rows if r.get("scored") for i, c in enumerate(r["majority_calls"])
                    if not c["acceptable"] and c["robust"] is not False)
    return failed + max(wrong.values(), default=0) >= SILENT_RUNS


def decide(scores: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    polls = sorted({s["poll_id"] for s in scores})
    if not polls:
        raise ValueError("no scores")
    silent: dict[str, list[str]] = {}
    for system in SYSTEMS:
        silent[system] = []
        for poll in polls:
            rows = [s for s in scores if s["system"] == system and s["poll_id"] == poll]
            if sorted(r["run"] for r in rows) != list(range(1, RUNS + 1)):
                raise ValueError(f"{system} {poll}: need runs 1 to {RUNS}")
            if silently_wrong(rows):
                silent[system].append(poll)
    only_single = [p for p in silent["single"] if p not in silent["pipeline"]]
    names = {s: sum(r["leakage"]["must_not_term_hits"] for r in scores if r["system"] == s and r.get("scored"))
             for s in SYSTEMS}
    return {"choice": "pipeline" if len(only_single) >= POLLS_NEEDED else "single", "silently_wrong": silent,
            "only_single_wrong": only_single, "names_in_reports": names, "fix_names_first": any(names.values())}


def main(argv: Sequence[str] | None = None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])
    try:
        if args == ["writer"]:
            print("\n".join(import_writer()))
        elif args == ["labels"]:
            print("\n".join(import_labels()))
        elif len(args) == 2 and args[0] == "decide":
            print(json.dumps(decide(json.loads(Path(args[1]).read_text(encoding="utf-8"))), indent=2))
        else:
            print(__doc__)
            return 2
    except (ValueError, FileNotFoundError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
