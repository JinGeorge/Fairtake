"""Compare the level wording with the count wording on saved results (spec §27). SCORER ONLY. Makes no LLM call.

    python -m eval.check_wording

The old headline stated a majority level; the new one states the largest view and the counts, or that no view is clearly ahead.
For every stance-level result in the saved single-call reports this measures how often each
is wrong, and how far the stated count is from the key. The counts and calls themselves are
not changed by the wording, so the strict majority score stays the reported metric.
"""

from __future__ import annotations

from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from eval.build_unseen import unseen_settings
from eval.fresh_test import ROOT as FRESH_ROOT
from eval.keys import load_truth
from eval.match import match_stances, match_sub_issues
from eval.score import score_report
from eval.second_writer import ROOT as SECOND_ROOT
from pipeline.config import REPO_ROOT, Settings, load_config
from pipeline.finalize import headline
from schema.report import Report


@dataclass(frozen=True)
class CheckedHeadline:
    source: str
    poll_id: str
    run: str
    sub_issue: str
    level_ok: bool  # the old headline: the majority level and its leader are acceptable (8.3)
    leader_ok: bool  # the new headline: the views it names as largest are the largest in the key;
    #                  if it says no view is clearly ahead, that is acceptable (8.3)
    count_error: int  # stated count of the largest view, minus the key's count for the same view
    share_error: float  # the same in percentage points of respondents


def _largest(counts: dict[str, int]) -> set[str]:
    top = max(counts.values(), default=0)
    return {v for v, c in counts.items() if c == top and c}


def check_report(source: str, run: str, report: Report, settings: Settings) -> list[CheckedHeadline]:
    truth = load_truth(report.poll_id, settings)
    members = {s.id: {t.stance_id: list(t.response_ids) for t in s.themes} for s in report.sub_issues}
    pairs = match_sub_issues([(t.id, t.labels, list(t.groups)) for t in truth.sub_issues], list(members.items()))
    level_ok = {c["sub_issue"]: c["acceptable"] for c in score_report(report, settings)["majority_calls"]
                if c["level"] == "stance"}
    subs = {s.id: s for s in report.sub_issues}
    out = []
    for tsub in truth.sub_issues:
        if tsub.id not in pairs:
            raise ValueError(f"{report.poll_id} {run}: no reported part matches {tsub.id}")
        sub = subs[pairs[tsub.id]]
        mapping = match_stances(tsub.labels, members[sub.id], list(tsub.groups)).mapping
        stated = _largest({t.stance_id: t.count for t in sub.themes})
        named = {mapping.get(s, f"extra:{s}") for s in stated}
        count = max(t.count for t in sub.themes)
        # Named views tie on the stated count; the worst one is what a reader could be misled by.
        errors = [count - tsub.counts.get(v, 0) for v in named]
        error = max(errors, key=abs)
        true_count = count - error
        share = 100 * (count / report.n_respondents - true_count / truth.n_respondents)
        close = sub.stance_result.kind == "no_clear_majority" and len(stated) == 1
        out.append(CheckedHeadline(source, report.poll_id, run, tsub.id, level_ok[tsub.id],
                                   level_ok[tsub.id] if close else named == _largest(tsub.counts), error, share))
    return out


def new_leaks(report: Report, settings: Settings) -> int:
    """Leaks in the report once its headline is rebuilt with today's wording."""
    labels = {s.id: {t.stance_id: t.label for t in s.themes} for s in report.sub_issues}
    text = headline(report.n_respondents, report.n_invited, report.excluded, report.sub_issues, labels)
    return sum(score_report(report.model_copy(update={"overall_summary": text}), settings)["leakage"].values())


def summary(rows: Sequence[CheckedHeadline]) -> str:
    n = len(rows)
    errors = [abs(r.count_error) for r in rows]
    return (f"{n} results; level wrong {sum(not r.level_ok for r in rows)}, "
            f"largest view wrong {sum(not r.leader_ok for r in rows)}; stated count exact {errors.count(0)}, "
            f"off by 1-2 {sum(1 <= e <= 2 for e in errors)}, by 3 or more {sum(e >= 3 for e in errors)} "
            f"(most {max(errors, default=0)}); largest share error {max((abs(r.share_error) for r in rows), default=0):.0f} points")


def _check_file(job: tuple[str, Path, Settings]) -> tuple[list[CheckedHeadline], int]:
    source, path, settings = job
    report = Report.model_validate_json(path.read_text(encoding="utf-8"))
    return check_report(source, path.stem.rsplit("_", 1)[-1], report, settings), new_leaks(report, settings)


def main() -> int:
    cfg = load_config()
    sources = [("unseen", "unseen-20261222/strong", unseen_settings(settings=cfg), 36),
               ("second", "second-20261222/single", unseen_settings(SECOND_ROOT, cfg), 18),
               ("dev", "final-20261222/strong", cfg, 15), ("dev check", "single-mode-check/single", cfg, 5),
               ("fresh", "fresh-test/new", unseen_settings(FRESH_ROOT, cfg), 18)]
    jobs = []
    for source, folder, settings, expected in sources:
        paths = [p for p in sorted((REPO_ROOT / "results" / folder).glob("*.json")) if ".output" not in p.name]
        if len(paths) != expected:
            raise SystemExit(f"{folder}: expected {expected} reports, found {len(paths)}")
        jobs += [(source, p, settings) for p in paths]
    with ProcessPoolExecutor(cfg.eval.workers) as pool:
        results = list(pool.map(_check_file, jobs))
    rows = [r for found, _ in results for r in found]
    for source, *_ in sources:
        print(f"{source:10} {summary([r for r in rows if r.source == source])}")
    print(f"{'all':10} {summary(rows)}")
    print(f"leaks with the new headline: {sum(leaks for _, leaks in results)}\n")
    for r in rows:
        if not r.level_ok or not r.leader_ok or abs(r.count_error) >= 3:
            print(f"{r.source:9} {r.poll_id} {r.run} {r.sub_issue}: level {'ok' if r.level_ok else 'WRONG'}, "
                  f"largest view {'ok' if r.leader_ok else 'WRONG'}, count {r.count_error:+d}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
