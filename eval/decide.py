"""Keep the pipeline or switch to a single call (spec §8.6). SCORER ONLY.

Usage::

    python -m eval.decide results/<folder>/scores.json

Applies the rule to a finished ``eval.run_all --systems pipeline,strong,double``
run. The thresholds are constants, not settings: they were fixed before the test
polls existed and must not be tuned. ``pipeline`` is the two-pass pipeline, since
removed from the code: this still reads saved scores, and a new run of it needs
commit ``ba472f8``.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from statistics import mean
from typing import Any

SYSTEMS = ("pipeline", "strong", "double")
RUNS = 3
SILENT_RUNS = 2  # results out of RUNS that make a poll silently wrong
PIPELINE_OVER_STRONG = 3  # fewer silently wrong polls needed
PIPELINE_OVER_DOUBLE = 2
DOUBLE_OVER_STRONG = 2
MAX_FALSE_WARNINGS = 0.25  # share of acceptable calls with one possible result that carry a warning


@dataclass(frozen=True)
class Tally:
    silent_polls: list[str]
    false_warning_rate: float
    minority_recall: float | None
    leakage: int
    failed_runs: int


@dataclass(frozen=True)
class Decision:
    choice: str
    tallies: dict[str, Tally]
    checks: list[tuple[str, bool]]


def _silently_wrong(row: Mapping[str, Any]) -> bool:
    if not row.get("scored"):
        return True  # no usable report after the retry
    return any(not c["acceptable"] and c["robust"] is not False for c in row["majority_calls"])


def _tally(rows: Sequence[Mapping[str, Any]], polls: Sequence[str]) -> Tally:
    scored = [r for r in rows if r.get("scored")]
    # Calls that could carry a warning; a choice question has no group-level call.
    # Where the key allows several results, a warning is a fair answer, so those calls are left out.
    acceptable = [c for r in scored for c in r["majority_calls"]
                  if c["acceptable"] and not c["ambiguous"] and c["robust"] is not None]
    recalls = [r["minority_recall"] for r in scored if r["minority_recall"] is not None]
    return Tally(
        silent_polls=[p for p in polls if sum(_silently_wrong(r) for r in rows if r["poll_id"] == p) >= SILENT_RUNS],
        false_warning_rate=mean([c["robust"] is False for c in acceptable]) if acceptable else 0.0,
        minority_recall=mean(recalls) if recalls else None,
        leakage=sum(r["leakage"]["total"] for r in scored),
        failed_runs=len(rows) - len(scored),
    )


def decide(scores: Sequence[Mapping[str, Any]]) -> Decision:
    polls = sorted({s["poll_id"] for s in scores})
    if not polls:
        raise ValueError("no scores")
    for system in SYSTEMS:
        for poll in polls:
            runs = sorted(s["run"] for s in scores if s["system"] == system and s["poll_id"] == poll)
            if runs != list(range(1, RUNS + 1)):
                raise ValueError(f"{system} {poll}: need runs 1 to {RUNS}, got {runs}")
    t = {s: _tally([r for r in scores if r["system"] == s], polls) for s in SYSTEMS}
    silent = {s: len(t[s].silent_polls) for s in SYSTEMS}

    def warns_little(s: str) -> bool:
        return t[s].false_warning_rate <= MAX_FALSE_WARNINGS

    def no_worse(s: str) -> bool:
        ours, base = t[s].minority_recall, t["strong"].minority_recall
        recall_ok = base is None or (ours is not None and ours >= base)
        return recall_ok and t[s].leakage <= t["strong"].leakage

    pipeline = [
        (f"pipeline: at least {PIPELINE_OVER_STRONG} fewer silently wrong polls than the single call",
         silent["strong"] - silent["pipeline"] >= PIPELINE_OVER_STRONG),
        (f"pipeline: at least {PIPELINE_OVER_DOUBLE} fewer than the double call",
         silent["double"] - silent["pipeline"] >= PIPELINE_OVER_DOUBLE),
        (f"pipeline: false warnings on at most {MAX_FALSE_WARNINGS:.0%} of calls", warns_little("pipeline")),
        ("pipeline: minority recall and leakage no worse than the single call", no_worse("pipeline")),
    ]
    double = [
        (f"double call: at least {DOUBLE_OVER_STRONG} fewer silently wrong polls than the single call",
         silent["strong"] - silent["double"] >= DOUBLE_OVER_STRONG),
        (f"double call: false warnings on at most {MAX_FALSE_WARNINGS:.0%} of calls", warns_little("double")),
        ("double call: minority recall and leakage no worse than the single call", no_worse("double")),
    ]
    if all(ok for _, ok in pipeline):
        choice = "pipeline"
    elif all(ok for _, ok in double):
        choice = "double"
    else:
        choice = "strong"
    return Decision(choice, t, pipeline + double)


def format_decision(d: Decision) -> str:
    lines = ["| system | silently wrong polls | false warnings | minority recall | leakage | failed runs |",
             "|---|---|---|---|---|---|"]
    for s, t in d.tallies.items():
        recall = "-" if t.minority_recall is None else f"{t.minority_recall:.3f}"
        lines.append(f"| {s} | {len(t.silent_polls)} | {t.false_warning_rate:.0%} | {recall} | {t.leakage} "
                     f"| {t.failed_runs} |")
    lines.append("")
    for s, t in d.tallies.items():
        lines.append(f"- {s}, silently wrong: {', '.join(t.silent_polls) or 'none'}")
    lines.append("")
    lines += [f"- [{'x' if ok else ' '}] {text}" for text, ok in d.checks]
    lines += ["", f"Decision: {d.choice}"]
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])
    if len(args) != 1:
        print(__doc__)
        return 2
    try:
        decision = decide(json.loads(Path(args[0]).read_text(encoding="utf-8")))
    except ValueError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    print(format_decision(decision))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
