"""Does a new writing prompt find more common ground? (spec §24) SCORER SIDE ONLY. At most ``MAX_CALLS`` LLM calls.

    python -m eval.find_common_ground try a1         # 3 new reports per dev poll with the prompt as it is now, judged
    python -m eval.find_common_ground summaries a1   # its summaries against today's; refused unless ``try`` passed

Dev polls only. The groupings and names are replayed, so only the writing differs. Kept in ``results/common-ground-2``.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from eval.common_ground import RESULTS, SAVED_CACHE, ReplayClient, judge_all, rows_of, with_keys
from eval.judge import CountedTransport, _each, faithfulness_call, reasons_call, split_call, stated_call, views_of
from pipeline.config import Settings, load_config
from pipeline.llm import LLMClient, LLMError, Transport, make_transport
from pipeline.loader import list_poll_ids, load_poll
from pipeline.prepare import prepare
from pipeline.prompting import PROMPTS
from pipeline.single import run_analysis
from schema.report import Report

OUT = RESULTS / "common-ground-2"
TODAY = RESULTS / "judge-common" / "reports"
WORKERS = 5
RUNS = (1, 2, 3)
# The rules, fixed before the first call: not settings, never tuned.
MAX_CALLS = 160
MAX_WORDINGS = {"a": 3, "b": 2}
SUMMARY_CALLS = 30  # two new reports per poll, three calls each; today's answers and the reasons are saved
MIN_REPORTS, MIN_POLLS, MIN_SHARE, MAX_DROP = 8, 3, 0.60, 5.0


def found(rows: Sequence[dict], answers: Mapping[str, dict], polls: Sequence[str]) -> dict:
    """The first three lines of the pass mark. ``rows`` hold the points of ``len(RUNS)`` reports per poll."""
    useful = [r for r in rows if answers[r["key"]]["useful"]]
    reports, places = {r["source"] for r in useful}, {r["poll"] for r in useful}
    passed = (len(reports) >= MIN_REPORTS and len(places) >= MIN_POLLS and len(useful) >= MIN_SHARE * len(rows))
    return {"passed": passed, "useful_points": f"{len(useful)} of {len(rows)}",
            "reports_with_a_useful_point": f"{len(reports)} of {len(polls) * len(RUNS)}",
            "polls_with_a_useful_point": f"{len(places)} of {len(polls)}",
            "reports_without_points": len(polls) * len(RUNS) - len({r["source"] for r in rows})}


def counted_part(report: Report) -> list:
    """Everything code decides, which a new prompt must not change."""
    return [(s.id, s.stance_result, s.group_result, [(t.stance_id, t.count) for t in s.themes]) for s in report.sub_issues]


def summary_check(new: Mapping[str, Sequence[bool]], old: Mapping[str, Sequence[bool]]) -> dict:
    out: dict[str, Any] = {}
    for part in ("supported", "stated"):
        share = {k: 100 * sum(v[part]) / len(v[part]) for k, v in (("new", new), ("today", old))}
        out[part] = {"new": f"{sum(new[part])} of {len(new[part])}", "today": f"{sum(old[part])} of {len(old[part])}",
                     "change_points": round(share["new"] - share["today"], 1),
                     "passed": share["new"] >= share["today"] - MAX_DROP}
    return {"passed": all(v["passed"] for v in out.values()), **out}


def judge_summaries(client: LLMClient, settings: Settings, pid: str, report: Report,
                    reasons: Mapping[str, Sequence[str]]) -> dict[str, list[dict]]:
    """``reasons`` is the poll's one list, by view, so every report is held to the same reasons."""
    poll = load_poll(pid, settings)
    views = views_of(report, prepare(poll, settings.pipeline, settings.scrub).scrubbed)
    out = {}
    for part, listed, call in (
            ("supported", split_call(client, poll, views), lambda vs, rs: faithfulness_call(client, poll, vs, rs)),
            ("stated", reasons, lambda vs, rs: stated_call(client, vs, rs))):
        rows = [{"view": v.id, "claim": c} for v in views for c in listed[v.id]]
        rows = [{"id": f"{part[0]}{i}", **r} for i, r in enumerate(rows, 1)]
        judged = call([v for v in views if any(r["view"] == v.id for r in rows)], rows) if rows else {}
        out[part] = [{"poll": pid, **r, "yes": judged[r["id"]][part]} for r in rows]
    return out


def main(argv: Sequence[str] | None = None, transport: Transport | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("try", "summaries"))
    parser.add_argument("name", help="version and wording, such as a1 or b2")
    args = parser.parse_args(argv)
    folder = OUT / args.name

    def refuse(why: str) -> int:
        print(f"error: {why}", file=sys.stderr)
        return 2

    def save(name: str, value: Any) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")

    if args.name[1:] not in map(str, range(1, MAX_WORDINGS.get(args.name[:1], 0) + 1)):
        return refuse(f"the rules allow only {MAX_WORDINGS} wordings")
    result_file = folder / "result.json"
    if args.command == "try" and result_file.exists():
        return refuse(f"{args.name} is already measured")
    if args.command == "summaries" and not (result_file.exists() and json.loads(result_file.read_text())["passed"]):
        return refuse(f"{args.name} hasn't passed the common-ground part")

    settings = load_config()
    llm = settings.judge.as_llm(settings.llm)
    log = OUT / "calls.jsonl"
    judge = LLMClient(llm, CountedTransport(transport or make_transport(llm), log, MAX_CALLS), cache_dir=OUT / ".llm_cache")
    polls = list_poll_ids(settings)
    try:
        if args.command == "try":
            prompts = {p.name: p.read_text(encoding="utf-8") for p in PROMPTS.glob("*.md")}
            save("prompts.json", prompts)
            unreviewed = settings.model_copy(update={
                "pipeline": settings.pipeline.model_copy(update={"privacy_review": False})})
            writer = settings.llm.model_copy(update={"max_retries": 0})  # silent retries would not be counted
            counted = CountedTransport(transport or make_transport(writer), log, MAX_CALLS)

            def write(job: str) -> Report:
                pid, run = job.split("|")
                client = ReplayClient(writer, counted, SAVED_CACHE["dev"], OUT / ".llm_cache", int(run))
                report = run_analysis(load_poll(pid, settings), unreviewed, client).report
                save(f"{pid}_run{run}.json", report.model_dump(mode="json"))
                return report

            reports = _each(write, [f"{pid}|{run}" for pid in polls for run in RUNS], WORKERS)
            rows = []
            for job, report in reports.items():
                pid = job.split("|")[0]
                if counted_part(report) != counted_part(_read(TODAY / f"{pid}_run1.json")):
                    return refuse(f"{job}: a count or majority call changed")
                texts = prepare(load_poll(pid, settings), settings.pipeline, settings.scrub).scrubbed
                rows += rows_of(report, texts, job)
            rows = with_keys(rows, args.name)
            answers = judge_all(judge, rows) if rows else {}
            save("points.json", [{**r, "judge": answers[r["key"]]} for r in rows])
            result = found(rows, answers, polls)
            result["replaced_for_leakage"] = {j: r.meta.leak_replacements for j, r in reports.items() if r.meta.leak_replacements}
            save("result.json", result)
            for r in sorted(rows, key=lambda r: r["source"]):
                a = answers[r["key"]]
                failed = [p for p in ("shared", "specific", "new") if not a[p]]
                print(f"{r['source']} {len(a['supporting_ids'])}/{len(r['sides'])} "
                      f"{'useful' if a['useful'] else 'NOT ' + '+'.join(failed)} | {r['point']}")
        else:
            left = MAX_CALLS - judge.transport.total
            runs = (1, 2) if left >= SUMMARY_CALLS else (1,)

            def list_reasons(pid: str) -> dict[str, list[str]]:
                poll = load_poll(pid, settings)
                texts = prepare(poll, settings.pipeline, settings.scrub).scrubbed
                return reasons_call(judge, poll, views_of(_read(TODAY / f"{pid}_run1.json"), texts))

            reasons = _each(list_reasons, polls, WORKERS)
            got: dict[str, dict[str, list[bool]]] = {}
            details = {}
            for name, where in (("today", TODAY), ("new", folder)):
                jobs = {f"{pid}|{r}": _read(where / f"{pid}_run{r}.json") for pid in polls for r in runs}
                done = _each(lambda j, jobs=jobs: judge_summaries(
                    judge, settings, j.split("|")[0], jobs[j], reasons[j.split("|")[0]]), list(jobs), WORKERS)
                details[name] = done
                got[name] = {p: [x["yes"] for d in done.values() for x in d[p]] for p in ("supported", "stated")}
            save("summary_details.json", details)
            result = {"reports_per_poll": len(runs), **summary_check(got["new"], got["today"])}
            save("summaries.json", result)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    except LLMError as err:
        print(f"stopped: {err}", file=sys.stderr)
        return 1
    return 0


def _read(path: Path) -> Report:
    return Report.model_validate_json(path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    raise SystemExit(main())
