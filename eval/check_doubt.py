"""Measure the doubtful-result rules on saved results (spec §18). SCORER ONLY. Makes no LLM call.

    python -m eval.check_doubt

The rules and the pass mark were fixed before the first run and must not be tuned.
Both rules failed, so the app doesn't use them; they are kept here as the record.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from eval.build_unseen import unseen_settings
from eval.score import score_report
from eval.second_writer import ROOT as SECOND_ROOT
from pipeline.config import REPO_ROOT, Settings, load_config
from pipeline.count import majority_kind
from schema.report import Kind, Report

MIN_CAUGHT = 0.5  # share of wrong calls
MIN_POLLS = 2  # different polls with a caught wrong call
MAX_FALSE_WARNINGS = 0.25  # share of acceptable calls, unseen and second-writer sets
RULES = ("A", "B")
LOCKED = ("unseen", "second")
Call = tuple[Kind, str | None]  # kind and leader


def if_other_placed(counts: Mapping[str, int], n_other: int, n: int, clear: Fraction, margin: Fraction) -> set[Call]:
    """Rule A: the calls possible if some of the ``n_other`` responses belong to the views in ``counts``.

    A call depends only on the leader's count and the runner-up's. So for each possible
    leader it is enough to try every split between it and its strongest rival.
    """
    calls = set()
    for lead in counts:
        rivals = [v for v in counts if v != lead]
        rival = max(rivals, key=lambda v: counts[v], default=None)
        for to_lead in range(n_other + 1):
            for to_rival in range(n_other - to_lead + 1 if rival else 1):
                moved = {**counts, lead: counts[lead] + to_lead}
                if rival:
                    moved[rival] += to_rival
                calls.add(majority_kind(moved, n, clear, margin))
    return calls - {majority_kind(counts, n, clear, margin)}


def if_one_vote_changes(counts: Mapping[str, int], n: int, clear: Fraction, margin: Fraction) -> set[Call]:
    """The second half of rule B: the calls possible if one of the ``n`` responses moves or is left out.

    Responses in none of ``counts`` (other, not addressed) are the rest of ``n``.
    """
    outside = n - sum(counts.values())
    sources = [v for v in counts if counts[v]] + ([None] if outside else [])
    calls = set()
    for source in sources:
        without = {v: c - (v == source) for v, c in counts.items()}
        calls.add(majority_kind(without, n, clear, margin))
        if n > 1:
            calls.add(majority_kind(without, n - 1, clear, margin))
        calls |= {majority_kind({**without, v: without[v] + 1}, n, clear, margin) for v in counts}
    return calls - {majority_kind(counts, n, clear, margin)}


@dataclass(frozen=True)
class CheckedCall:
    source: str
    poll_id: str
    run: str
    sub_issue: str
    level: str
    acceptable: bool
    ambiguous: bool
    warned: dict[str, bool]


def _warnings(counts: dict[str, int], reported: tuple, other: int, n: int, settings: Settings) -> dict[str, bool]:
    rule = (settings.pipeline.clear_majority_exact, settings.pipeline.plurality_margin_exact)
    if majority_kind(counts, n, *rule) != reported:
        raise ValueError("the saved call does not match its counts")
    a = bool(if_other_placed(counts, other, n, *rule))
    return {"A": a, "B": a or bool(if_one_vote_changes(counts, n, *rule))}


def check_report(source: str, run: str, report: Report, settings: Settings) -> list[CheckedCall]:
    """One entry per call. The scorer pairs its sub-issues with the report's by content, so the warnings
    are attached through a copy of the report that carries them in ``robust``."""
    n, marked = report.n_respondents, {}
    for rule in RULES:
        copy = report.model_copy(deep=True)
        for sub in copy.sub_issues:
            s, g = sub.stance_result, sub.group_result
            s.robust = not _warnings({t.stance_id: t.count for t in sub.themes}, (s.kind, s.stance_id),
                                     sub.other_count, n, settings)[rule]
            if g:
                g.robust = not _warnings({"for": g.for_, "against": g.against}, (g.kind, g.group),
                                         sub.other_count, n, settings)[rule]
        marked[rule] = score_report(copy, settings)["majority_calls"]
    return [CheckedCall(source, report.poll_id, run, a["sub_issue"], a["level"], a["acceptable"], a["ambiguous"],
                        {"A": a["robust"] is False, "B": b["robust"] is False})
            for a, b in zip(marked["A"], marked["B"], strict=True)
            # No result at this level: a choice question. A wrongly missing one still counts.
            if not (a["robust"] is None and a["acceptable"])]


def verdict(calls: Sequence[CheckedCall], rule: str) -> tuple[bool, str]:
    wrong = [c for c in calls if not c.acceptable]
    caught = [c for c in wrong if c.warned[rule]]
    fair = [c for c in calls if c.source in LOCKED and c.acceptable and not c.ambiguous]
    false = [c for c in fair if c.warned[rule]]
    polls = {c.poll_id for c in caught}
    passed = (bool(wrong) and len(caught) >= MIN_CAUGHT * len(wrong) and len(polls) >= MIN_POLLS
              and len(false) <= MAX_FALSE_WARNINGS * len(fair))
    return passed, (f"rule {rule}: caught {len(caught)} of {len(wrong)} wrong calls on {len(polls)} polls; "
                    f"{len(false)} false warnings in {len(fair)} calls ({len(false) / max(len(fair), 1):.0%}): "
                    f"{'PASS' if passed else 'FAIL'}")


def _check_file(job: tuple[str, Path, Settings]) -> list[CheckedCall]:
    source, path, settings = job
    report = Report.model_validate_json(path.read_text(encoding="utf-8"))
    return check_report(source, path.stem.rsplit("_", 1)[-1], report, settings)


def saved_calls() -> list[CheckedCall]:
    cfg = load_config()
    unseen, second = unseen_settings(settings=cfg), unseen_settings(SECOND_ROOT, cfg)
    sources = [("unseen", "unseen-20261222/strong", unseen, 36), ("second", "second-20261222/single", second, 18),
               ("dev", "final-20261222/strong", cfg, 15), ("dev check", "single-mode-check/single", cfg, 5)]
    jobs = []
    for source, folder, settings, expected in sources:
        paths = [p for p in sorted((REPO_ROOT / "results" / folder).glob("*.json")) if ".output" not in p.name]
        if len(paths) != expected:
            raise SystemExit(f"{folder}: expected {expected} reports, found {len(paths)}")
        jobs += [(source, p, settings) for p in paths]
    with ProcessPoolExecutor(cfg.eval.workers) as pool:
        return [c for calls in pool.map(_check_file, jobs) for c in calls]


def main() -> int:
    calls = saved_calls()
    for source in dict.fromkeys(c.source for c in calls):
        mine = [c for c in calls if c.source == source]
        fair = [c for c in mine if c.acceptable and not c.ambiguous]
        print(f"{source:10} {len(mine)} calls, {sum(not c.acceptable for c in mine)} wrong; false warnings "
              + ", ".join(f"{r} {sum(c.warned[r] for c in fair)}/{len(fair)}" for r in RULES))
    print()
    for c in calls:
        if not c.acceptable or any(c.warned.values()):
            print(f"{'ok   ' if c.acceptable else 'WRONG'} {c.source:9} {c.poll_id} {c.run} {c.sub_issue}/{c.level}"
                  f"  warned by: {', '.join(r for r in RULES if c.warned[r]) or 'none'}"
                  f"{'  (several results allowed)' if c.ambiguous else ''}")
    print()
    results = {r: verdict(calls, r) for r in RULES}
    print("\n".join(text for _, text in results.values()))
    print("Decision:", next((f"use rule {r}" for r in RULES if results[r][0]), "neither rule"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
