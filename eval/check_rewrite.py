"""Does rewording only the leaking texts work? (spec §25) SCORER SIDE ONLY. At most ``MAX_CALLS`` LLM calls.

    python -m eval.check_rewrite run r1      # 9 reports per dev poll: 3 with saved first answers, 6 new
    python -m eval.check_rewrite meaning r1  # judge the summaries before and after their rewrite

Dev polls only, with the saved groupings and names. Kept in ``results/rewrite``. ``r2`` is for one changed prompt.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from eval.common_ground import RESULTS, SAVED_CACHE, ReplayClient
from eval.find_common_ground import OUT as WRITING
from eval.judge import (
    MIN_MEMBERS, CountedTransport, View, _each, faithfulness_call, reasons_call, split_call, stated_call,
)
from pipeline.config import load_config
from pipeline.llm import LLMClient, LLMError, Transport, make_transport
from pipeline.loader import list_poll_ids, load_poll
from pipeline.prepare import prepare
from pipeline.single import run_analysis

OUT = RESULTS / "rewrite"
WORKERS = 5
RUNS = range(1, 10)
# The rules, fixed before the first call: not settings, never tuned.
MAX_CALLS = 110
NAMES = ("r1", "r2")
MAX_REPLACED, MAX_FEWER = 3, 2


def texts_of(written: Mapping[str, Any]) -> dict[str, str]:
    out = {f"{sid}.{stance}.summary": t for sid, part in written["summaries"].items() for stance, t in part.items()}
    return out | {f"{sid}.common_ground.{i}": p["point"] for sid, part in written["common_ground"].items()
                  for i, p in enumerate(part)}


def replaced(rows: Sequence[Mapping[str, Any]]) -> dict:
    """``rows``: one per report, with its rewritten texts and the places the leak check replaced."""
    summaries = [r["job"] for r in rows if any(p.endswith(".summary") for p in r["replaced"])]
    return {"passed": len(summaries) <= MAX_REPLACED, "reports": len(rows),
            "reports_with_a_rewrite": sum(bool(r["rewritten"]) for r in rows),
            "reports_with_a_replaced_summary": len(summaries), "which": summaries,
            "points_dropped": sum(".common_ground." in p for r in rows for p in r["replaced"])}


def meaning(before: Mapping[str, Sequence[bool]], after: Mapping[str, Sequence[bool]]) -> dict:
    out: dict[str, Any] = {}
    for part in ("supported", "stated"):
        out[part] = {"before": f"{sum(before[part])} of {len(before[part])}", "after": f"{sum(after[part])} of {len(after[part])}",
                     "passed": sum(after[part]) >= sum(before[part]) - MAX_FEWER}
    return {"passed": all(v["passed"] for v in out.values()), **out}


def main(argv: Sequence[str] | None = None, transport: Transport | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("run", "meaning"))
    parser.add_argument("name", choices=NAMES)
    args = parser.parse_args(argv)
    folder = OUT / args.name

    def save(name: str, value: Any) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")

    def refuse(why: str) -> int:
        print(f"error: {why}", file=sys.stderr)
        return 2

    done = folder / "result.json"
    if args.command == "run" and done.exists():
        return refuse(f"{args.name} is already measured")
    if args.command == "meaning" and not (done.exists() and json.loads(done.read_text(encoding="utf-8"))["passed"]):
        return refuse(f"{args.name} hasn't passed the first part")

    settings = load_config()
    log = OUT / "calls.jsonl"
    polls = {pid: load_poll(pid, settings) for pid in list_poll_ids(settings)}
    try:
        if args.command == "run":
            unreviewed = settings.model_copy(update={
                "pipeline": settings.pipeline.model_copy(update={"privacy_review": False})})
            writer = settings.llm.model_copy(update={"max_retries": 0})  # silent retries would not be counted
            counted = CountedTransport(transport or make_transport(writer), log, MAX_CALLS)

            def write(job: str) -> dict:
                pid, run = job.split("|")
                client = ReplayClient(writer, counted, SAVED_CACHE["dev"], WRITING / ".llm_cache", int(run))
                result = run_analysis(polls[pid], unreviewed, client)
                last = texts_of(result.trace["write"])
                first = texts_of(result.trace.get("write_first", result.trace["write"]))
                views = {f"{s.id}.{t.stance_id}.summary": {"topic": s.description, "label": t.label, "ids": t.response_ids}
                         for s in result.report.sub_issues for t in s.themes}
                return {"job": job, "poll": pid, "replaced": result.report.meta.leak_replacements,
                        "rewritten": {k: {"before": first[k], "after": last[k], **views.get(k, {})}
                                      for k in first if first[k] != last[k]}}

            rows = list(_each(write, [f"{pid}|{run}" for pid in polls for run in RUNS], WORKERS).values())
            save("rows.json", rows)
            result = replaced(rows)
            save("result.json", result)
            for r in rows:
                for k, t in r["rewritten"].items():
                    print(f"{r['job']} {k}{' STILL LEAKS' if k in r['replaced'] else ''}\n  - {t['before']}\n  + {t['after']}")
                for k in set(r["replaced"]) - set(r["rewritten"]):
                    print(f"{r['job']} {k} REPLACED, not reworded")
        else:
            llm = settings.judge.as_llm(settings.llm)
            judge = LLMClient(llm, CountedTransport(transport or make_transport(llm), log, MAX_CALLS), cache_dir=OUT / ".llm_cache")
            rows = json.loads((folder / "rows.json").read_text(encoding="utf-8"))

            def judge_poll(pid: str) -> dict[str, dict[str, list]]:
                """Every rewritten summary of the poll, before and after, against one list of reasons per view."""
                texts = prepare(polls[pid], settings.pipeline, settings.scrub).scrubbed
                changed = [(k, t) for r in rows if r["poll"] == pid for k, t in r["rewritten"].items()
                           if k.endswith(".summary") and len(t["ids"]) >= MIN_MEMBERS]

                def view(vid: str, k: str, t: Mapping[str, Any], text: str) -> View:
                    return View(vid, k.split(".")[0], t["topic"], t["label"], text, {r: texts[r] for r in t["ids"]})

                places = {k: view(f"v{i}", k, t, "") for i, (k, t) in enumerate(dict(changed).items(), 1)}
                listed = reasons_call(judge, polls[pid], list(places.values()))
                out = {}
                for side in ("before", "after"):
                    views = [view(f"v{i}", k, t, t[side]) for i, (k, t) in enumerate(changed, 1)]
                    split = split_call(judge, polls[pid], views)
                    reasons = {v.id: listed[places[k].id] for v, (k, _) in zip(views, changed, strict=True)}
                    out[side] = {}
                    for part, claims, call in (
                            ("supported", split, lambda vs, rs: faithfulness_call(judge, polls[pid], vs, rs)),
                            ("stated", reasons, lambda vs, rs: stated_call(judge, vs, rs))):
                        items = [{"view": v.id, "claim": c} for v in views for c in claims[v.id]]
                        items = [{"id": f"{part[0]}{i}", **x} for i, x in enumerate(items, 1)]
                        got = call([v for v in views if any(x["view"] == v.id for x in items)], items) if items else {}
                        out[side][part] = [{"poll": pid, **x, "yes": got[x["id"]][part]} for x in items]
                return out

            with_change = sorted({r["poll"] for r in rows for k, t in r["rewritten"].items()
                                  if k.endswith(".summary") and len(t["ids"]) >= MIN_MEMBERS})
            judged = _each(judge_poll, with_change, WORKERS)
            save("meaning_details.json", judged)
            sides = {side: {part: [x["yes"] for d in judged.values() for x in d[side][part]] for part in ("supported", "stated")}
                     for side in ("before", "after")}
            result = meaning(sides["before"], sides["after"])
            save("meaning.json", result)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    except LLMError as err:
        print(f"stopped: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
