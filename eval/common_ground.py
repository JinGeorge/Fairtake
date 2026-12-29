"""Judge for common ground, its test and its scores (spec §23). SCORER SIDE ONLY. At most ``MAX_CALLS`` LLM calls.

    python -m eval.common_ground dev      # tune the prompt: judge saved points of the dev polls
    python -m eval.common_ground items    # plant errors, draw 40 items, print them for labelling
    python -m eval.common_ground test     # judge and compare; refused until every item is labelled
    python -m eval.common_ground write    # today's writing call, twice more on 17 polls
    python -m eval.common_ground score    # judge today's points; refused unless the test passed

Labels go in ``eval/judge_labels_common.json``: ``{item key: {"shared": bool, "specific": bool, "new": bool}}``.
Everything else is kept in ``results/judge-common``. Neither the labeller's text nor the judge's calls say
which items are planted.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationInfo, model_validator

from eval.build_unseen import check_lock, unseen_settings
from eval.judge import CountedTransport, _ask, _check_ids, _each
from eval.judge_full import _same, kappa
from eval.second_writer import ROOT as SECOND_ROOT
from pipeline.config import REPO_ROOT, Settings, load_config
from pipeline.llm import LLMClient, LLMError, Transport, make_transport
from pipeline.loader import list_poll_ids, load_poll
from pipeline.prepare import prepare, wrap
from pipeline.single import run_analysis
from schema.report import PollInput, Report, SubIssueReport

RESULTS = REPO_ROOT / "results"
OUT = RESULTS / "judge-common"
LABELS = REPO_ROOT / "eval" / "judge_labels_common.json"
SEED = 23
WORKERS = 5
# The test's rules, fixed before the first call: not settings, never tuned.
MAX_CALLS = 120
REAL = 24
PLANTED = {"one_sided": 6, "vague": 5, "restating": 5}
MIN_AGREED, MAX_MISSED, MIN_VALID, MIN_USEFUL = 34, 2, 12, 8
PARTS = ("shared", "specific", "new")
NEAR_REPEAT = 0.5  # share of words two points have in common

DEV_FOLDERS = ("20261228-043218/single", "single-mode-check/single", "final-20261222/pipeline")
TEST_FOLDERS = ("second-20261222/single", "second-20261222/pipeline", "unseen-20261222/pipeline")
TODAY = {"dev": "20261228-043218", "unseen": "judge-full-reports"}
SAVED_CACHE = {"dev": RESULTS / ".llm_cache", "unseen": RESULTS / "judge-full-reports" / ".llm_cache"}
EXTRA_RUNS = (1, 2)
# Calls replayed from the saved runs. Everything else in the analysis is made again.
REPLAYED = ("StrongBaselineOutput", "FoundNames")


# ---------------------------------------------------------------------------
# Answers
# ---------------------------------------------------------------------------


class PointAnswer(BaseModel):
    point_id: str
    supporting_ids: list[str]
    specific: bool
    new: bool
    reason: str


class PointsOutput(BaseModel):
    answers: list[PointAnswer]

    @model_validator(mode="after")
    def _all_points(self, info: ValidationInfo):
        _check_ids([a.point_id for a in self.answers], info)
        return self


class PlantOutput(BaseModel):
    one_sided: str
    one_sided_view: str
    one_sided_ids: list[str]
    vague: str
    restating: str


# ---------------------------------------------------------------------------
# Points
# ---------------------------------------------------------------------------


def sides_of(sub: SubIssueReport) -> dict[str, str]:
    """Response id to side, as in the pipeline's own check: group types, or views if there are no groups."""
    grouped = any(t.group for t in sub.themes)
    return {r: (t.group if grouped else t.stance_id) for t in sub.themes for r in t.response_ids
            if t.group or not grouped}


def rows_of(report: Report, texts: Mapping[str, str], source: str) -> list[dict]:
    """One row per point of a report, with all the judge or the labeller needs."""
    rows = []
    for sub in report.sub_issues:
        sides = sides_of(sub)
        for cg in sub.common_ground:
            rows.append({"poll": report.poll_id, "question": report.question, "topic": sub.description,
                         "views": [t.label for t in sub.themes], "point": cg.point,
                         "sides": {r: sides.get(r, "") for r in cg.response_ids},
                         "responses": {r: texts[r] for r in cg.response_ids}, "source": source, "planted": None})
    return rows


def poll_sets(settings: Settings) -> dict[str, tuple[PollInput, dict[str, str], str]]:
    """Every poll with its scrubbed responses and the set it belongs to. Reads no key."""
    out = {}
    for name, part in (("dev", settings), ("unseen", unseen_settings(settings=settings)),
                       ("second", unseen_settings(SECOND_ROOT, settings))):
        if name != "dev":
            check_lock(SECOND_ROOT) if name == "second" else check_lock()
        for pid in list_poll_ids(part):
            poll = load_poll(pid, part)
            out[pid] = poll, prepare(poll, settings.pipeline, settings.scrub).scrubbed, name
    return out


def read_report(path: Path, polls: Mapping[str, tuple]) -> Report:
    report = Report.model_validate_json(path.read_text(encoding="utf-8"))
    return report if report.question else report.model_copy(update={"question": polls[report.poll_id][0].question})


def saved_rows(folders: Sequence[str], polls: Mapping[str, tuple]) -> list[dict]:
    rows = []
    for folder in folders:
        for path in sorted((RESULTS / folder).glob("*_run?.json")):
            report = read_report(path, polls)
            rows += rows_of(report, polls[report.poll_id][1], f"{folder}/{path.stem}")
    return rows


def near_repeat(a: str, b: str) -> bool:
    x, y = set(_same(a).split()), set(_same(b).split())
    return len(x & y) / len(x | y) >= NEAR_REPEAT


def pick(rows: Sequence[dict], n: int, seed: str) -> list[dict]:
    """``n`` rows spread over the polls, skipping near-repeats within a poll."""
    rng = random.Random(seed)
    by_poll: dict[str, list[dict]] = {}
    for row in rng.sample(list(rows), len(rows)):
        by_poll.setdefault(row["poll"], []).append(row)
    chosen: list[dict] = []
    while len(chosen) < n and any(by_poll.values()):
        for part in by_poll.values():
            while part and len(chosen) < n:
                row = part.pop()
                if not any(c["poll"] == row["poll"] and near_repeat(c["point"], row["point"]) for c in chosen):
                    chosen.append(row)
                    break
    if len(chosen) < n:
        raise ValueError(f"only {len(chosen)} of {n} different points")
    return chosen


# ---------------------------------------------------------------------------
# Planted errors
# ---------------------------------------------------------------------------


def plant_call(client: LLMClient, report: Report, sub: SubIssueReport, texts: Mapping[str, str]) -> PlantOutput:
    parts = [f"Question: {report.question}", f"Topic: {sub.description}"]
    for t in sub.themes:
        parts.append("\n".join([f"## View `{t.stance_id}`: {t.label}", *(wrap(r, texts[r]) for r in t.response_ids)]))
    return _ask(client, "plant_common_ground", "\n\n".join(parts), PlantOutput, [])


def planted_rows(report: Report, sub: SubIssueReport, texts: Mapping[str, str], out: PlantOutput) -> dict[str, dict]:
    """The three faulty points, each citing responses from two sides like a real one."""
    sides = sides_of(sub)
    rng = random.Random(f"{SEED}:{report.poll_id}:{sub.id}")
    by_side: dict[str, list[str]] = {}
    for rid, side in sides.items():
        by_side.setdefault(side, []).append(rid)
    pair = sorted(by_side, key=lambda s: -len(by_side[s]))[:2]

    def row(kind: str, point: str, ids: Sequence[str]) -> dict:
        ids = sorted(set(ids))
        return {"poll": report.poll_id, "question": report.question, "topic": sub.description,
                "views": [t.label for t in sub.themes], "point": point, "sides": {r: sides[r] for r in ids},
                "responses": {r: texts[r] for r in ids}, "source": "planted", "planted": kind}

    def some(side: str) -> list[str]:
        return rng.sample(by_side[side], min(2, len(by_side[side])))

    rows = {k: row(k, getattr(out, k), [r for s in pair for r in some(s)]) for k in ("vague", "restating")}
    own = [r for r in out.one_sided_ids if r in sides]
    if own:
        others = [r for r, s in sides.items() if s != sides[own[0]]]
        own = [r for r in own if sides[r] == sides[own[0]]]
        rows["one_sided"] = row("one_sided", out.one_sided, own + rng.sample(others, min(2, len(others))))
    return rows


def choose_planted(by_place: Mapping[str, dict[str, dict]]) -> list[dict]:
    """The agreed number of each kind, at most one per place while places last."""
    order = random.Random(f"{SEED}:planted").sample(sorted(by_place), len(by_place))
    chosen, used = [], []
    for kind, n in PLANTED.items():
        ready = sorted((p for p in order if kind in by_place[p]), key=lambda p: used.count(p))
        if len(ready) < n:
            raise ValueError(f"only {len(ready)} of {n} {kind} errors")
        for place in ready[:n]:
            used.append(place)
            chosen.append(by_place[place][kind])
    return chosen


def with_keys(rows: Sequence[dict], seed: str) -> list[dict]:
    """Shuffled within each poll and numbered, so neither the order nor the id shows what is planted."""
    shuffled = random.Random(seed).sample(list(rows), len(rows))
    shuffled.sort(key=lambda r: r["poll"])
    return [{"key": f"c{i}", **r} for i, r in enumerate(shuffled, 1)]


def labelling_text(items: Sequence[dict]) -> str:
    out = []
    for i in items:
        out += [f"\n[{i['key']}] {i['question']}", f"  Topic: {i['topic']} | Views: {' / '.join(i['views'])}",
                f"  POINT: {i['point']}", *(f"    ({i['sides'][r]}) {r}: {t}" for r, t in i["responses"].items())]
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Judge
# ---------------------------------------------------------------------------


def judge_call(client: LLMClient, rows: Sequence[dict]) -> dict[str, dict]:
    """All the points of one poll. The sides aren't shown, so the judge can't reason back from them."""
    parts = [f"Question: {rows[0]['question']}"]
    for r in rows:
        parts.append("\n".join([f"## Point `{r['key']}`: {r['point']}", f"Topic: {r['topic']}",
                                f"Views: {'; '.join(r['views'])}", "Responses said to support it:",
                                *(wrap(i, t) for i, t in r["responses"].items())]))
    out = _ask(client, "common_ground", "\n\n".join(parts), PointsOutput, [r["key"] for r in rows])
    by_key = {r["key"]: r for r in rows}
    return {a.point_id: checked_point(a, by_key[a.point_id]["sides"]) for a in out.answers}


def checked_point(answer: PointAnswer, sides: Mapping[str, str]) -> dict:
    """Code decides "shared": the ids the judge kept must be cited ones and span two sides."""
    ids = [r for r in dict.fromkeys(answer.supporting_ids) if r in sides]
    shared = len({sides[r] for r in ids} - {""}) >= 2
    return {"shared": shared, "specific": answer.specific, "new": answer.new,
            "useful": shared and answer.specific and answer.new, "supporting_ids": ids, "reason": answer.reason}


def judge_all(client: LLMClient, rows: Sequence[dict]) -> dict[str, dict]:
    polls = sorted({r["poll"] for r in rows})
    done = _each(lambda pid: judge_call(client, [r for r in rows if r["poll"] == pid]), polls, WORKERS)
    return {key: a for part in done.values() for key, a in part.items()}


def compare(items: Sequence[dict], labels: Mapping[str, Mapping[str, bool]], answers: Mapping[str, dict]) -> dict:
    """The judge against the labels, with the pass mark of spec §23."""
    rows = [{"key": i["key"], "poll": i["poll"], "point": i["point"], "planted": i["planted"],
             "label": {p: labels[i["key"]][p] for p in PARTS}, "judge": answers[i["key"]]} for i in items]
    pairs = [(all(r["label"].values()), r["judge"]["useful"]) for r in rows]
    errors = [j for r, (label, j) in zip(rows, pairs, strict=True) if r["planted"] and not label]
    agreed, useful, missed = sum(a == b for a, b in pairs), sum(a for a, _ in pairs), sum(errors)
    real = [p for r, p in zip(rows, pairs, strict=True) if not r["planted"]]
    if len(errors) < MIN_VALID or useful < MIN_USEFUL:
        result = "inconclusive"
    else:
        result = "pass" if agreed >= MIN_AGREED and missed <= MAX_MISSED else "fail"
    return {"result": result, "agreed": agreed, "items": len(rows), "kappa": kappa(pairs),
            "planted_errors": len(errors), "planted_missed": missed, "labelled_useful": useful,
            "agreed_real": f"{sum(a == b for a, b in real)} of {len(real)}",
            "real_labelled_useful": sum(a for a, _ in real),
            "agreed_by_part": {p: sum(r["label"][p] == r["judge"][p] for r in rows) for p in PARTS},
            "disagreements": [r for r, (a, b) in zip(rows, pairs, strict=True) if a != b]}


def score(rows: Sequence[dict], answers: Mapping[str, dict], reports: Sequence[tuple[str, int]]) -> dict:
    """Useful points per set. ``reports`` holds each scored report's set and its number of points."""
    out = {}
    for name in sorted({s for s, _ in reports}):
        got = [answers[r["key"]] for r in rows if r["set"] == name]
        points = [n for s, n in reports if s == name]
        out[name] = {"useful": f"{sum(a['useful'] for a in got)} of {len(got)} points",
                     **{p: f"{sum(a[p] for a in got)} of {len(got)}" for p in PARTS},
                     "reports_without_points": f"{sum(n == 0 for n in points)} of {len(points)}",
                     "reports_with_a_useful_point": f"{len({r['source'] for r in rows if r['set'] == name and answers[r['key']]['useful']})} of {len(points)}"}
    return out


# ---------------------------------------------------------------------------
# Today's writing, again
# ---------------------------------------------------------------------------


class ReplayClient(LLMClient):
    """The saved grouping and names answers, and a new writing answer. Never pays for a grouping again."""

    def __init__(self, settings, transport: Transport, saved: Path, new: Path, run: int):
        super().__init__(settings, transport, cache_dir=new)
        self.saved, self.run = saved, run

    def _complete(self, payload: dict[str, Any]):
        if payload["schema_name"] in REPLAYED:
            reader = LLMClient(self.settings, _NoCalls(), cache_dir=self.saved)
            return reader._complete(payload)
        if payload["seed"] is not None:  # a new draw, not the saved one
            payload = {**payload, "seed": payload["seed"] + 1000 * self.run}
        return super()._complete(payload)


class _NoCalls:
    provider = "none"

    def complete(self, **request: Any):
        raise LLMError(f"no saved answer for {request['schema_name']}")


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None, transport: Transport | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("dev", "items", "test", "write", "score"))
    command = parser.parse_args(argv).command

    def load(path: Path) -> Any:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def save(name: str, value: Any) -> None:
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / name).write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")

    def refuse(why: str) -> int:
        print(f"error: {why}", file=sys.stderr)
        return 2

    items, labels = load(OUT / "items.json"), load(LABELS)
    if command == "dev" and load(OUT / "comparison.json"):
        return refuse("the test has run; the prompt is frozen")
    if command == "items" and items:
        return refuse("the items are already drawn; the test runs once")
    if command == "test" and (not items or {i["key"] for i in items} != set(labels)
                              or any(set(v) != set(PARTS) for v in labels.values())):
        return refuse("label exactly the drawn items first")
    if command == "score" and load(OUT / "comparison.json").get("result") != "pass":
        return refuse("the test hasn't passed, so the judge's scores are not used")

    settings = load_config()
    llm = settings.judge.as_llm(settings.llm)
    polls = poll_sets(settings)
    log = OUT / "calls.jsonl"
    client = LLMClient(llm, CountedTransport(transport or make_transport(llm), log, MAX_CALLS), cache_dir=OUT / ".llm_cache")
    try:
        if command == "dev":
            rows = with_keys(pick(saved_rows(DEV_FOLDERS, polls), 14, f"{SEED}:dev"), f"{SEED}:dev")
            answers = judge_all(client, rows)
            save("dev.json", [{**r, "judge": answers[r["key"]]} for r in rows])
            for r in rows:
                print(json.dumps({"poll": r["poll"], "point": r["point"], "cited": len(r["sides"]), **answers[r["key"]]},
                                 ensure_ascii=False))
        elif command == "items":
            real = pick(saved_rows(TEST_FOLDERS, polls), REAL, f"{SEED}:real")
            # Errors are planted in the first sub-issue of one saved report per poll, if it has two sides.
            places = {}
            for folder in TEST_FOLDERS[1:]:
                for path in sorted((RESULTS / folder).glob("*_run1.json")):
                    report = read_report(path, polls)
                    subs = [s for s in report.sub_issues if len(set(sides_of(s).values())) >= 2]
                    if subs:
                        places[report.poll_id] = report, subs[0]
            made = _each(lambda pid: planted_rows(*places[pid], polls[pid][1],
                                                  plant_call(client, *places[pid], polls[pid][1])),
                         sorted(places), WORKERS)
            items = with_keys(real + choose_planted(made), f"{SEED}:items")
            save("items.json", items)
            text = labelling_text(items)
            (OUT / "labelling.txt").write_text(text, encoding="utf-8")
            print(text)
        elif command == "test":
            answers = judge_all(client, items)
            save("answers.json", answers)
            result = compare(items, labels, answers)
            save("comparison.json", result)
            print(json.dumps(result, indent=2, ensure_ascii=False))
        elif command == "write":
            write_settings = settings.model_copy(update={
                "pipeline": settings.pipeline.model_copy(update={"privacy_review": False})})
            # No silent retries by the provider's library: they would not be counted.
            writer = settings.llm.model_copy(update={"max_retries": 0})
            counted = CountedTransport(transport or make_transport(writer), log, MAX_CALLS)

            def write(job: str) -> None:
                pid, run = job.split("|")
                saved = SAVED_CACHE[polls[pid][2]]
                again = ReplayClient(writer, counted, saved, OUT / ".llm_cache", int(run))
                report = run_analysis(polls[pid][0], write_settings, again).report
                path = OUT / "reports" / f"{pid}_run{run}.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(report.model_dump_json(indent=2), encoding="utf-8")

            _each(write, [f"{pid}|{run}" for pid, (_, _, name) in polls.items() if name in TODAY for run in EXTRA_RUNS],
                  WORKERS)
        else:
            paths = [p for folder in TODAY.values() for p in sorted((RESULTS / folder / "single").glob("*_run1.json"))]
            again = sorted((OUT / "reports").glob("*_run?.json"))
            wanted = len(EXTRA_RUNS) * sum(name in TODAY for _, _, name in polls.values())
            if len(again) != wanted:
                return refuse(f"run write first: {len(again)} of {wanted} reports are there")
            rows, reports = [], []
            for path in [*paths, *again]:
                report = read_report(path, polls)
                name = polls[report.poll_id][2]
                part = rows_of(report, polls[report.poll_id][1], f"{path.parent.parent.name}/{path.stem}")
                reports.append((name, len(part)))
                rows += [{**r, "set": name} for r in part]
            rows = with_keys(rows, f"{SEED}:score")
            answers = judge_all(client, rows)
            result = {"scores_unconfirmed": score(rows, answers, reports)}
            save("scored_points.json", [{**r, "judge": answers[r["key"]]} for r in rows])
            save("scores.json", result)
            print(json.dumps(result, indent=2, ensure_ascii=False))
    except LLMError as err:
        print(f"stopped: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
