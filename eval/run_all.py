"""Run systems on the dev polls and score them (spec §8.5).

Usage::

    python -m eval.run_all --fresh-cache          # the results table: pipeline and strong
    python -m eval.run_all --systems strong --runs 1 --polls poll5_security_cameras

Writes ``results/<timestamp>/``:

- ``<system>/<poll>_run<k>.json``: every report
- ``<system>/<poll>_run<k>.output.json``: the parsed LLM output behind it (the
  pipeline's stage trace), synthetic eval data only; never do this with real responses
- ``scores.json``: per-poll, per-run scores, plus any errors
- ``summary.md``: mean ± sd per system over polls and runs, then per poll
- ``run_info.json``: commit, models and settings behind the results
- ``alternatives_used.json``: overlay alternative labels the scorer accepted

``--fresh-cache`` starts from an empty LLM cache inside the output folder, so no
answer is replayed from an earlier run and latency is real.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean, stdev
from typing import Any

from baseline import double_call, single_call, single_call_naive
from pipeline import run as pipeline_run
from pipeline import single as single_mode
from eval.build_unseen import check_lock, unseen_settings
from eval.score import score_report
from eval.second_writer import ROOT as SECOND_ROOT
from pipeline.config import REPO_ROOT, Settings, load_config
from pipeline.llm import LLMClient, LLMError
from pipeline.loader import list_poll_ids, load_poll
from pipeline.seeds import base_seed_for
from schema.report import PollInput, Report

SystemFn = Callable[[PollInput, Settings, LLMClient, int], tuple[Report, Any]]
SYSTEMS: dict[str, SystemFn] = {
    "pipeline": pipeline_run.run,
    "strong": single_call.run,
    "naive": single_call_naive.run,
    "double": double_call.run,
    "single": single_mode.run,  # what the app runs: the strong baseline's grouping, then calls 3 and 4
}
PIPELINE_CALLS = ("call1_design", "call1b_other", "call2a_code", "call2b_code", "call3_write", "call4_privacy")
MODEL_SLOTS = {"pipeline": PIPELINE_CALLS, "strong": ("single_group",), "naive": ("baseline",),
               "double": ("single_group",), "single": ("single_group", "call3_write", "call4_privacy")}
DEFAULT_SYSTEMS = "pipeline,strong"  # the naive baseline runs only when asked for (spec §7)
RUN_SEED_STEP = 10  # pass A, pass B and Call 1 use base, base+1, base+2; runs must not overlap

SUMMARY_METRICS = [
    ("stance_macro_f1", "macro-F1"),
    ("stance_accuracy", "accuracy"),
    ("share_mae", "share MAE"),
    ("minority_recall", "minority recall"),
    ("majority_calls_correct", "calls correct"),
    ("majority_calls_acceptable", "calls acceptable"),
    ("wrong_unflagged", "wrong & unflagged"),
    ("flag_rate", "flag rate"),
    ("accuracy_agreed", "accuracy, agreed labels"),
    ("accuracy_contested", "accuracy, contested labels"),
    ("pass_agreement", "pass agreement"),
    ("exclusion_agreement", "exclusion agreement"),
    ("group_type_accuracy", "group type acc."),
    ("response_group_accuracy", "response group acc."),
    ("exclusion_precision", "excl. precision"),
    ("exclusion_recall", "excl. recall"),
    ("leakage_total", "leakage"),
    ("llm_calls", "LLM calls"),
    ("cost_usd", "cost (USD)"),
    ("latency_s", "latency (s)"),
]

POLL_METRICS = [
    ("stance_macro_f1", "macro-F1"),
    ("minority_recall", "minority recall"),
    ("majority_calls_correct", "calls correct"),
    ("wrong_unflagged", "wrong & unflagged"),
    ("flag_rate", "flag rate"),
    ("leakage_total", "leakage"),
    ("llm_calls", "LLM calls"),
]


def run_seed(poll_id: str, run_index: int) -> int:
    return base_seed_for(poll_id) + RUN_SEED_STEP * (run_index - 1)


def _value(score: dict[str, Any], key: str) -> float | None:
    if key == "leakage_total":
        return score["leakage"]["total"]
    value = score.get(key)
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _mean_sd(values: Sequence[float]) -> str:
    if not values:
        return "-"
    if len(values) == 1:
        return f"{values[0]:.3f}"
    return f"{mean(values):.3f} ± {stdev(values):.3f}"


def summarise(scores: Sequence[dict[str, Any]], systems: Sequence[str]) -> str:
    """Markdown table: one row per metric, one column per system (mean ± sd over every poll and run)."""
    lines = ["| metric | " + " | ".join(systems) + " |", "|---|" + "---|" * len(systems)]
    for key, name in SUMMARY_METRICS:
        cells = []
        for system in systems:
            values = [v for s in scores if s["system"] == system and s.get("scored")
                      for v in [_value(s, key)] if v is not None]
            cells.append(_mean_sd(values))
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    lines.append("")
    for system in systems:
        rows = [s for s in scores if s["system"] == system]
        failed = [s for s in rows if "error" in s]
        lines.append(f"- {system}: {len(rows) - len(failed)} of {len(rows)} runs scored"
                     + (f"; {len(failed)} failed" if failed else ""))
    lines += ["", "Per poll:", "", "| poll | system | " + " | ".join(name for _, name in POLL_METRICS) + " |",
              "|---|---|" + "---|" * len(POLL_METRICS)]
    for poll_id in sorted({s["poll_id"] for s in scores}):
        for system in systems:
            rows = [s for s in scores if s["system"] == system and s["poll_id"] == poll_id and s.get("scored")]
            cells = [_mean_sd([v for s in rows for v in [_value(s, key)] if v is not None]) for key, _ in POLL_METRICS]
            lines.append(f"| {poll_id} | {system} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def run_info(systems: Sequence[str], runs: int, polls: Sequence[str], settings: Settings,
             fresh_cache: bool) -> dict[str, Any]:
    """What produced a results folder. Settings hold the key's variable name, never the key."""
    def git(*args: str) -> str | None:
        try:
            return subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True,
                                  check=True).stdout.rstrip()
        except (OSError, subprocess.CalledProcessError):
            return None

    changes = git("status", "--short")
    return {
        "started_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "commit": git("rev-parse", "HEAD"),
        "uncommitted_files": changes.splitlines() if changes is not None else None,
        "systems": list(systems), "runs": runs, "polls": list(polls), "fresh_cache": fresh_cache,
        "llm": settings.llm.model_dump(mode="json"),
        "pipeline": settings.pipeline.model_dump(mode="json"),
        "eval": settings.eval.model_dump(mode="json"),
    }


def _plain(value: Any) -> Any:
    return value.model_dump(mode="json") if hasattr(value, "model_dump") else str(value)


def _run_one(system: str, poll_id: str, k: int, settings: Settings, client: LLMClient,
             out_dir: Path) -> dict[str, Any]:
    row: dict[str, Any] = {"system": system, "poll_id": poll_id, "run": k}
    poll = load_poll(poll_id, settings)
    for attempt in (1, 2):  # a failed run is retried once; a poor score never is (spec §8.6)
        try:
            report, output = SYSTEMS[system](poll, settings, client, run_seed(poll_id, k))
            break
        except LLMError as err:
            print(f"{system} {poll_id} run {k}: attempt {attempt} failed ({err})", file=sys.stderr)
            row["error" if attempt == 2 else "first_error"] = str(err)
    else:
        return row
    report.meta.run_index = 1  # eval runs are repeats for stability, not re-runs (spec §6)
    folder = out_dir / system
    (folder / f"{poll_id}_run{k}.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    if output is not None:
        text = (output.model_dump_json(indent=2) if hasattr(output, "model_dump_json")
                else json.dumps(output, indent=2, default=_plain))
        (folder / f"{poll_id}_run{k}.output.json").write_text(text, encoding="utf-8")
    row.update(score_report(report, settings))
    print(f"{system} {poll_id} run {k}: done", file=sys.stderr)
    return row


def run_all(systems: Sequence[str], runs: int, polls: Sequence[str], settings: Settings, client: LLMClient,
            out_dir: Path, workers: int = 1) -> list[dict[str, Any]]:
    """Run and score everything, up to ``workers`` runs at a time. Scores keep system, poll, run order."""
    for system in systems:
        (out_dir / system).mkdir(parents=True, exist_ok=True)
    jobs = [(system, poll_id, k) for system in systems for poll_id in polls for k in range(1, runs + 1)]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        # The double call waits for the others, so with a cache its first call is the strong baseline's own run.
        done = {}
        for later in (False, True):
            batch = [job for job in jobs if (job[0] == "double") == later]
            done.update(zip(batch, pool.map(lambda job: _run_one(*job, settings, client, out_dir), batch)))
    scores = [done[job] for job in jobs]

    (out_dir / "scores.json").write_text(json.dumps(scores, indent=2), encoding="utf-8")
    (out_dir / "summary.md").write_text(summarise(scores, systems), encoding="utf-8")
    used = sorted({a for s in scores for a in s.get("alternatives_used", [])})
    (out_dir / "alternatives_used.json").write_text(json.dumps(used, indent=2), encoding="utf-8")
    return scores


def main(argv: Sequence[str] | None = None) -> int:
    settings = load_config()
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--systems", default=DEFAULT_SYSTEMS, help="comma-separated: " + ", ".join(SYSTEMS))
    parser.add_argument("--runs", type=int, default=settings.eval.n_runs)
    parser.add_argument("--polls", default="", help="comma-separated poll ids (default: all dev polls)")
    parser.add_argument("--unseen", action="store_true", help="use the locked unseen polls (spec §8.6) instead of dev")
    parser.add_argument("--second", action="store_true", help="use the second unseen set (spec §8.7) instead of dev")
    parser.add_argument("--out", default="", help="output folder (default: results/<timestamp>)")
    parser.add_argument("--workers", type=int, default=settings.eval.workers, help="runs at the same time")
    parser.add_argument("--fresh-cache", action="store_true", help="start from an empty LLM cache in the output folder")
    args = parser.parse_args(argv)
    if args.workers < 1:
        parser.error("--workers must be at least 1")

    if args.unseen and args.second:
        parser.error("choose --unseen or --second")
    if args.unseen:
        check_lock()
        settings = unseen_settings(settings=settings)
    if args.second:
        check_lock(SECOND_ROOT)
        settings = unseen_settings(SECOND_ROOT, settings)
    systems = [s for s in args.systems.split(",") if s]
    unknown = set(systems) - set(SYSTEMS)
    if unknown:
        parser.error(f"unknown systems: {sorted(unknown)}")
    polls = [p for p in args.polls.split(",") if p] or list_poll_ids(settings)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    out_dir = Path(args.out) if args.out else REPO_ROOT / settings.eval.results_dir / stamp

    out_dir = out_dir.resolve()
    cache = out_dir / ".llm_cache"
    if args.fresh_cache and cache.exists():
        parser.error(f"{cache} already exists; choose another --out for a fresh cache")
    client = LLMClient(settings.llm, cache_dir=cache if args.fresh_cache else "config")
    try:
        for system in systems:  # fail before any call if a model is not set
            for slot in MODEL_SLOTS[system]:
                client.model_for(slot)
    except LLMError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    out_dir.mkdir(parents=True, exist_ok=True)
    info = run_info(systems, args.runs, polls, settings, args.fresh_cache)
    info["eval"]["workers"] = args.workers
    (out_dir / "run_info.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    run_all(systems, args.runs, polls, settings, client, out_dir, workers=args.workers)
    print((out_dir / "summary.md").read_text(encoding="utf-8"))
    print(f"Results: {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
