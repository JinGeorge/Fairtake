"""LLM judge pilot (spec §20). SCORER SIDE ONLY. Makes LLM calls, up to ``judge.max_calls`` in all.

    python -m eval.judge dev --max-calls 5 --workers 1   # tune on the dev reports; stop after 5 new calls
    python -m eval.judge split-test                      # claims of the test reports, before labelling
    python -m eval.label_page                            # the page for the hand labels
    python -m eval.judge test                            # refused until the labels are saved
    python -m eval.judge compare                         # judge against labels; no calls

Round 2 (new items, labelled by Claude) adds ``--round 2`` to the test commands.

The small test of the clearer coverage question (spec §21), at most 8 calls, kept in ``results/judge-small``:

    python -m eval.judge small-items     # list the reasons, draw 12 items and print them for labelling
    python -m eval.judge small-test      # judge and compare; refused until every item is labelled

The pilot is kept in ``results/judge-pilot``. Answers are cached, so a stopped
command continues where it left off. The judge sees the poll, the scrubbed
responses and the summaries: never a key, which system wrote the report, or
which claims are planted.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
import threading
import time
from collections.abc import Collection, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ValidationInfo, model_validator

from eval.build_unseen import check_lock, unseen_settings
from eval.second_writer import ROOT as SECOND_ROOT
from pipeline.config import REPO_ROOT, Settings, load_config
from pipeline.llm import Completion, LLMClient, LLMError, Transport, Usage, make_transport
from pipeline.loader import list_poll_ids, load_poll
from pipeline.prepare import escape, prepare, wrap
from schema.report import PollInput, Report

OUT = REPO_ROOT / "results" / "judge-pilot"
LABELS = {1: REPO_ROOT / "eval" / "judge_labels.json", 2: REPO_ROOT / "eval" / "judge_labels_round2.json"}
PROMPTS = Path(__file__).resolve().parent / "judge_prompts"
REPORTS = {"dev": REPO_ROOT / "results/20261228-043218/single", "test": REPO_ROOT / "results/second-20261222/single"}
SLOT = "baseline"  # LLMClient needs a slot name; the judge's settings hold the same model in every slot
SEED = 20
PLANTED = {"dev": 5, "test": 8}
MIN_MEMBERS = 3  # smaller views have no written summary
REAL_CLAIMS, COVERAGE_ITEMS = 12, 10  # hand-label sample, beside the planted claims
MAX_MISSED, MIN_VALID_PLANTED, MIN_AGREED = 1, 6, 25  # pass mark, set before the first call

# Small test of the clearer coverage question (spec §21). Its rules, fixed before the first call.
SMALL_OUT = REPO_ROOT / "results" / "judge-small"
SMALL_LABELS = REPO_ROOT / "eval" / "judge_labels_small.json"
SMALL_POLLS = ("poll2_dues_increase", "poll5_security_cameras")
SMALL_REAL, SMALL_PLANTED, SMALL_MAX_CALLS = 8, 4, 8
SMALL_MAX_MISSED, SMALL_MIN_VALID, SMALL_MIN_AGREED = 1, 3, 10
MIN_SHARED = 2  # people who must give a reason before it is checked


# ---------------------------------------------------------------------------
# What is judged
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class View:
    id: str
    sub_issue: str
    topic: str
    label: str
    summary: str
    responses: dict[str, str]


def views_of(report: Report, texts: dict[str, str]) -> list[View]:
    themes = [(s, t) for s in report.sub_issues for t in s.themes if t.count >= MIN_MEMBERS and t.summary]
    return [View(f"v{i}", s.id, s.description, t.label, t.summary, {r: texts[r] for r in t.response_ids})
            for i, (s, t) in enumerate(themes, 1)]


def load_views(which: str, settings: Settings) -> dict[str, tuple[PollInput, list[View]]]:
    """Every poll of a set with its views. Reads polls and saved reports, never a key."""
    if which == "test":
        check_lock(SECOND_ROOT)
        settings = unseen_settings(SECOND_ROOT, settings)
    out = {}
    for pid in list_poll_ids(settings):
        poll = load_poll(pid, settings)
        report = Report.model_validate_json((REPORTS[which] / f"{pid}_run1.json").read_text(encoding="utf-8"))
        out[pid] = poll, views_of(report, prepare(poll, settings.pipeline, settings.scrub).scrubbed)
    return out


# ---------------------------------------------------------------------------
# Answers. ``context["ids"]`` holds the ids that must come back; a gap triggers the one repair call.
# ---------------------------------------------------------------------------


def _check_ids(got: Sequence[str], info: ValidationInfo) -> None:
    want = (info.context or {}).get("ids")
    if want is not None and sorted(got) != sorted(want):
        raise ValueError(f"missing ids {sorted(set(want) - set(got))}, unknown ids {sorted(set(got) - set(want))}, "
                         f"repeated ids {sorted({g for g in got if list(got).count(g) > 1})}")


class ViewClaims(BaseModel):
    view: str
    claims: list[str]


class SplitOutput(BaseModel):
    views: list[ViewClaims]

    @model_validator(mode="after")
    def _all_views(self, info: ValidationInfo):
        _check_ids([v.view for v in self.views], info)
        return self


class ClaimAnswer(BaseModel):
    claim_id: str
    supported: bool
    response_ids: list[str]
    reason: str


class FaithfulnessOutput(BaseModel):
    answers: list[ClaimAnswer]

    @model_validator(mode="after")
    def _all_claims(self, info: ValidationInfo):
        _check_ids([a.claim_id for a in self.answers], info)
        return self


class CoverageAnswer(BaseModel):
    item_id: str
    main_reason: str
    verdict: Literal["covered", "not_covered", "no_reason"]
    quote: str


class CoverageOutput(BaseModel):
    answers: list[CoverageAnswer]

    @model_validator(mode="after")
    def _all_items(self, info: ValidationInfo):
        _check_ids([a.item_id for a in self.answers], info)
        return self


# ---------------------------------------------------------------------------
# Claims, with planted errors
# ---------------------------------------------------------------------------


def planted_per_poll(polls: Sequence[str], n: int, seed: int = SEED) -> dict[str, int]:
    """``n`` planted errors, spread evenly over the polls."""
    order = sorted(polls)
    random.Random(seed).shuffle(order)
    return {pid: n // len(order) + (i < n % len(order)) for i, pid in enumerate(order)}


def with_planted(poll_id: str, split: dict[str, list[str]], views: Sequence[View], n: int, seed: int = SEED,
                 skip: Collection[tuple] = ()) -> list[dict]:
    """One poll's claims plus ``n`` taken from another view of the same sub-issue.

    Claims are mixed within each view before they get ids, so an id gives nothing away.
    ``skip`` holds (poll, view, claim) used in an earlier round.
    """
    rng = random.Random(f"{seed}:{poll_id}")
    options = [(to.id, claim) for to in views for source in views
               if to.id != source.id and to.sub_issue == source.sub_issue
               for claim in split[source.id] if claim not in split[to.id] and (poll_id, to.id, claim) not in skip]
    if len(options) < n:
        raise ValueError(f"{poll_id}: only {len(options)} of {n} errors can be planted")
    chosen = rng.sample(options, n)
    rows = []
    for view in views:
        mixed = [(c, False) for c in split[view.id]] + [(c, True) for to, c in chosen if to == view.id]
        rng.shuffle(mixed)
        rows += [{"view": view.id, "claim": c, "planted": p} for c, p in mixed]
    return [{"id": f"c{i}", **row} for i, row in enumerate(rows, 1)]


# ---------------------------------------------------------------------------
# Calls
# ---------------------------------------------------------------------------


class CountedTransport:
    """Logs every request, including failed ones, and stops at the limits."""

    def __init__(self, transport: Transport, log: Path, max_total: int, max_now: int | None = None):
        self.inner, self.log = transport, log
        self.provider = transport.provider
        self.max_total, self.max_now = max_total, max_now
        self.now = 0
        self.failed = False  # a provider error stops the command: the next call would likely fail too
        self._lock = threading.Lock()
        self.total = len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0

    def complete(self, **request: Any) -> Completion:
        with self._lock:
            if self.failed:
                raise LLMError("stopped, because an earlier call failed")
            if self.total >= self.max_total:
                raise LLMError(f"the pilot's limit of {self.max_total} calls is reached")
            if self.max_now is not None and self.now >= self.max_now:
                raise LLMError(f"stopped after {self.max_now} calls, as asked")
            self.total += 1
            self.now += 1
            number = self.total
        start = time.perf_counter()
        row: dict[str, Any] = {"call": number, "kind": request["schema_name"]}
        try:
            done = self.inner.complete(**request)
            row |= {"input_tokens": done.input_tokens, "output_tokens": done.output_tokens}
            return done
        except Exception as err:
            row["error"] = type(err).__name__
            self.failed = self.failed or not isinstance(err, LLMError)
            raise
        finally:
            row["seconds"] = round(time.perf_counter() - start, 1)
            with self._lock:
                self.log.parent.mkdir(parents=True, exist_ok=True)
                with self.log.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row) + "\n")
                print(json.dumps(row), file=sys.stderr, flush=True)


def _ask(client: LLMClient, prompt: str, user: str, model: type[BaseModel], ids: Sequence[str]):
    system = (PROMPTS / f"{prompt}.md").read_text(encoding="utf-8")
    return client.call_json(SLOT, system, user, model, Usage(), seed=SEED, context={"ids": list(ids)})


def _heading(view: View) -> str:
    return f"## View `{view.id}`: {view.label}\nTopic: {view.topic}"


def _summary(view: View) -> str:
    return f"<summary>{escape(view.summary)}</summary>"


def split_call(client: LLMClient, poll: PollInput, views: Sequence[View]) -> dict[str, list[str]]:
    user = "\n\n".join([f"Question: {poll.question}", *(f"{_heading(v)}\n{_summary(v)}" for v in views)])
    out = _ask(client, "split", user, SplitOutput, [v.id for v in views])
    return {v.view: v.claims for v in out.views}


def faithfulness_call(client: LLMClient, poll: PollInput, views: Sequence[View],
                      claims: Sequence[dict]) -> dict[str, dict]:
    parts = [f"Question: {poll.question}"]
    for v in views:
        parts.append("\n".join([_heading(v), "Responses:", *(wrap(r, t) for r, t in v.responses.items()), "Claims:",
                                *(f"- `{c['id']}`: {c['claim']}" for c in claims if c["view"] == v.id)]))
    out = _ask(client, "faithfulness", "\n\n".join(parts), FaithfulnessOutput, [c["id"] for c in claims])
    members = {c["id"]: next(v.responses for v in views if v.id == c["view"]) for c in claims}
    return {a.claim_id: checked_claim(a, members[a.claim_id]) for a in out.answers}


def checked_claim(answer: ClaimAnswer, members: dict[str, str]) -> dict:
    """A "yes" without a response of that view behind it becomes "no"."""
    ids = [r for r in answer.response_ids if r in members]
    return {"supported": answer.supported and bool(ids), "response_ids": ids, "reason": answer.reason,
            "changed_by_code": answer.supported and not ids}


def coverage_call(client: LLMClient, poll: PollInput, views: Sequence[View]) -> dict[str, dict]:
    parts = [f"Question: {poll.question}"]
    for v in views:
        parts.append("\n".join([_heading(v), _summary(v), "Responses:",
                                *(wrap(f"{v.id}-{r}", t) for r, t in v.responses.items())]))
    summaries = {f"{v.id}-{r}": v.summary for v in views for r in v.responses}
    out = _ask(client, "coverage", "\n\n".join(parts), CoverageOutput, list(summaries))
    return {a.item_id: checked_coverage(a, summaries[a.item_id]) for a in out.answers}


def _plain(text: str) -> str:
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    return re.sub(r"\s+", " ", text).strip(" .,;\"'").lower()


def checked_coverage(answer: CoverageAnswer, summary: str) -> dict:
    """``covered`` without words that are in the summary becomes ``not_covered``."""
    quote = _plain(answer.quote)
    bad = answer.verdict == "covered" and not (quote and quote in _plain(summary))
    return {"verdict": "not_covered" if bad else answer.verdict, "main_reason": answer.main_reason,
            "quote": answer.quote, "changed_by_code": bad}


# ---------------------------------------------------------------------------
# Coverage by reason (spec §21)
# ---------------------------------------------------------------------------


class Reason(BaseModel):
    reason: str
    response_ids: list[str]


class ViewReasons(BaseModel):
    view: str
    reasons: list[Reason]


class ReasonsOutput(BaseModel):
    views: list[ViewReasons]

    @model_validator(mode="after")
    def _all_views(self, info: ValidationInfo):
        _check_ids([v.view for v in self.views], info)
        return self


class StatedAnswer(BaseModel):
    reason_id: str
    stated: bool
    quote: str


class StatedOutput(BaseModel):
    answers: list[StatedAnswer]

    @model_validator(mode="after")
    def _all_reasons(self, info: ValidationInfo):
        _check_ids([a.reason_id for a in self.answers], info)
        return self


def reasons_call(client: LLMClient, poll: PollInput, views: Sequence[View]) -> dict[str, list[str]]:
    """The shared reasons of each view, from the responses alone: the summary is not shown."""
    parts = [f"Question: {poll.question}"]
    for v in views:
        parts.append("\n".join([_heading(v), "Responses:", *(wrap(r, t) for r, t in v.responses.items())]))
    out = _ask(client, "reasons", "\n\n".join(parts), ReasonsOutput, [v.id for v in views])
    members = {v.id: v.responses for v in views}
    return {v.view: [r.reason for r in v.reasons if len(set(r.response_ids) & set(members[v.view])) >= MIN_SHARED]
            for v in out.views}


def stated_call(client: LLMClient, views: Sequence[View], rows: Sequence[dict]) -> dict[str, dict]:
    """The view's label is left out, because it could give a planted reason away."""
    parts = ["\n".join([f"## View `{v.id}`\nTopic: {v.topic}", _summary(v), "Reasons:",
                        *(f"- `{r['id']}`: {r['claim']}" for r in rows if r["view"] == v.id)]) for v in views]
    out = _ask(client, "stated", "\n\n".join(parts), StatedOutput, [r["id"] for r in rows])
    summary = {r["id"]: next(v.summary for v in views if v.id == r["view"]) for r in rows}
    return {a.reason_id: checked_stated(a, summary[a.reason_id]) for a in out.answers}


def checked_stated(answer: StatedAnswer, summary: str) -> dict:
    """A "yes" needs words of the summary; every part of a quote shortened with "..." must be there."""
    parts = [p for p in (_plain(part) for part in re.split(r"\.{3}|\u2026", answer.quote)) if p]
    found = bool(parts) and all(p in _plain(summary) for p in parts)
    return {"stated": answer.stated and found, "quote": answer.quote, "changed_by_code": answer.stated and not found}


def small_items(rows: dict[str, list[dict]]) -> list[dict]:
    """Every planted reason, plus real ones spread over the views."""
    rng = random.Random(SEED)
    items = [{"key": f"{pid}:{r['id']}", "poll": pid, **r} for pid, part in rows.items() for r in part]
    by_view: dict[tuple[str, str], list[dict]] = {}
    for item in rng.sample(items, len(items)):
        if not item["planted"]:
            by_view.setdefault((item["poll"], item["view"]), []).append(item)
    picked: list[dict] = []
    while len(picked) < SMALL_REAL and any(by_view.values()):
        picked += [group.pop() for group in by_view.values() if group][: SMALL_REAL - len(picked)]
    if len(picked) < SMALL_REAL:
        raise ValueError(f"only {len(picked)} of {SMALL_REAL} real reasons to label")
    chosen = {i["key"] for i in picked} | {i["key"] for i in items if i["planted"]}
    return [i for i in items if i["key"] in chosen]


def labelling_text(items: Sequence[dict], data: dict[str, tuple[PollInput, list[View]]]) -> str:
    """What the labeller reads. Never says which items are planted."""
    out = []
    for i in items:
        view = next(v for v in data[i["poll"]][1] if v.id == i["view"])
        out.append(f"{i['key']}\n  Topic: {view.topic}\n  Summary: {view.summary}\n  Reason: {i['claim']}")
    return "\n\n".join(out)


def small_compare(items: Sequence[dict], labels: dict[str, bool], answers: dict[str, dict[str, dict]]) -> dict:
    rows = [{**i, "label": labels[i["key"]], "judge": answers[i["poll"]][i["id"]]["stated"],
             "quote": answers[i["poll"]][i["id"]]["quote"]} for i in items]
    errors = [r for r in rows if r["planted"] and not r["label"]]
    missed = sum(r["judge"] for r in errors)
    agreed = sum(r["judge"] == r["label"] for r in rows)
    go_on = missed <= SMALL_MAX_MISSED and agreed >= SMALL_MIN_AGREED
    return {"result": "inconclusive" if len(errors) < SMALL_MIN_VALID else "go on" if go_on else "stop",
            "agreed": agreed, "items": len(rows), "planted_errors": len(errors), "planted_missed": missed,
            "labelled_stated": sum(r["label"] for r in rows),
            "disagreements": [r for r in rows if r["judge"] != r["label"]]}


def small(command: str, settings: Settings, transport: Transport | None = None) -> int:
    def path(name: str) -> Path:
        return SMALL_OUT / name

    def load(p: Path) -> Any:
        return json.loads(p.read_text(encoding="utf-8"))

    def save(name: str, value: Any) -> None:
        SMALL_OUT.mkdir(parents=True, exist_ok=True)
        path(name).write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")

    if command == "small-test":
        labels = load(SMALL_LABELS) if SMALL_LABELS.exists() else {}
        items = load(path("items.json")) if path("items.json").exists() else []
        if not items or {i["key"] for i in items} != set(labels):
            print("error: label exactly the drawn items first", file=sys.stderr)
            return 2
    llm = settings.judge.as_llm(settings.llm)
    data = {pid: pair for pid, pair in load_views("dev", settings).items() if pid in SMALL_POLLS}
    counted = CountedTransport(transport or make_transport(llm), path("calls.jsonl"), SMALL_MAX_CALLS)
    client = LLMClient(llm, counted, cache_dir=path(".llm_cache"))
    try:
        if command == "small-items":
            reasons = _each(lambda pid: reasons_call(client, *data[pid]), list(data), len(data))
            planted = planted_per_poll(list(data), SMALL_PLANTED)
            rows = {pid: with_planted(pid, reasons[pid], data[pid][1], planted[pid]) for pid in data}
            items = small_items(rows)
            save("reasons.json", rows)
            save("items.json", items)
            print(labelling_text(items, data))
            return 0
        rows = load(path("reasons.json"))
        answers = _each(lambda pid: stated_call(client, data[pid][1], rows[pid]), list(data), len(data))
    except LLMError as err:
        print(f"stopped: {err}", file=sys.stderr)
        return 1
    save("answers.json", answers)
    result = small_compare(items, labels, answers)
    save("comparison.json", result)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def _save(name: str, data: Any) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / name).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _load(name: str) -> Any:
    return json.loads((OUT / name).read_text(encoding="utf-8"))


def _each(fn, polls: Sequence[str], workers: int) -> dict[str, Any]:
    """``fn`` for every poll. All finish or fail before the first error is raised, so no paid answer is lost."""
    with ThreadPoolExecutor(workers) as pool:
        futures = {pid: pool.submit(fn, pid) for pid in polls}
    return {pid: f.result() for pid, f in futures.items()}


def split_poll(client: LLMClient, poll: PollInput, views: Sequence[View], n_planted: int, seed: int = SEED,
               skip: Collection[tuple] = ()) -> list[dict]:
    return with_planted(poll.poll_id, split_call(client, poll, views), views, n_planted, seed, skip)


def judge_poll(client: LLMClient, poll: PollInput, views: Sequence[View], claims: Sequence[dict]) -> dict:
    return {"claims": faithfulness_call(client, poll, views, claims), "coverage": coverage_call(client, poll, views)}


def used_items(items: Sequence[dict], claims: dict[str, list[dict]]) -> set[tuple]:
    """What an earlier round labelled: (poll, view, claim) or (poll, view, coverage id). Claim ids change per round."""
    text = {(pid, c["id"]): c["claim"] for pid, rows in claims.items() for c in rows}
    return {(i["poll"], i["view"], text[i["poll"], i["id"]] if i["kind"] == "claim" else i["id"]) for i in items}


def sample_items(claims: dict[str, list[dict]], views: dict[str, list[View]], seed: int = SEED,
                 skip: Collection[tuple] = ()) -> list[dict]:
    """The items to label: every planted claim, plus real claims and responses spread over the views."""
    rng = random.Random(seed)

    def spread(rows: list[dict], n: int) -> list[dict]:
        """``n`` rows, taking one from each view before a second from any."""
        by_view: dict[tuple[str, str], list[dict]] = {}
        for row in rng.sample(rows, len(rows)):
            by_view.setdefault((row["poll"], row["view"]), []).append(row)
        order, picked = list(by_view.values()), []
        while len(picked) < n and any(order):
            picked += [group.pop() for group in order if group][: n - len(picked)]
        return picked

    all_claims = [{"kind": "claim", "poll": pid, "view": c["view"], "id": c["id"], "planted": c["planted"]}
                  for pid, rows in claims.items() for c in rows if (pid, c["view"], c["claim"]) not in skip]
    responses = [{"kind": "coverage", "poll": pid, "view": v.id, "id": f"{v.id}-{r}"}
                 for pid, vs in views.items() for v in vs for r in v.responses
                 if (pid, v.id, f"{v.id}-{r}") not in skip]
    chosen = [c for c in all_claims if c["planted"]] + spread([c for c in all_claims if not c["planted"]], REAL_CLAIMS)
    # Grouped by view, so the labeller reads each view's responses once.
    chosen.sort(key=lambda c: (c["poll"], c["view"], int(c["id"][1:])))
    picked = chosen + sorted(spread(responses, COVERAGE_ITEMS), key=lambda c: (c["poll"], c["id"]))
    return [{"key": f"{i['poll']}:{i['id']}", **i} for i in picked]


def compare(items: Sequence[dict], labels: dict[str, str], answers: dict) -> dict:
    """Judge against the hand labels, with the pass mark of spec §20."""
    missing = [i["key"] for i in items if i["key"] not in labels]
    if missing:
        raise ValueError(f"{len(missing)} items are not labelled")
    rows = []
    for i in items:
        a = answers[i["poll"]]["claims" if i["kind"] == "claim" else "coverage"][i["id"]]
        judge = ("supported" if a["supported"] else "not_supported") if i["kind"] == "claim" else a["verdict"]
        rows.append({**i, "label": labels[i["key"]], "judge": judge, "agree": labels[i["key"]] == judge})
    errors = [r for r in rows if r.get("planted") and r["label"] == "not_supported"]
    missed = sum(r["judge"] == "supported" for r in errors)
    agreed = sum(r["agree"] for r in rows)

    def share(part: list[dict]) -> str:
        return f"{sum(r['agree'] for r in part)} of {len(part)}"

    passed = missed <= MAX_MISSED and agreed >= MIN_AGREED
    result = "inconclusive" if len(errors) < MIN_VALID_PLANTED else "pass" if passed else "fail"
    return {"result": result, "planted_errors": len(errors), "planted_missed": missed,
            "agreed": agreed, "items": len(rows),
            "agreed_planted": share([r for r in rows if r.get("planted")]),
            "agreed_real_claims": share([r for r in rows if r["kind"] == "claim" and not r["planted"]]),
            "agreed_coverage": share([r for r in rows if r["kind"] == "coverage"]),
            "disagreements": [r for r in rows if not r["agree"]]}


def print_scores(claims: dict[str, list[dict]], answers: dict) -> None:
    for pid, a in answers.items():
        real = [c for c in claims[pid] if not c["planted"]]
        planted = [c for c in claims[pid] if c["planted"]]
        verdicts = [v["verdict"] for v in a["coverage"].values()]
        given = [v for v in verdicts if v != "no_reason"]
        print(f"{pid:24} claims supported {sum(a['claims'][c['id']]['supported'] for c in real)} of {len(real)}  "
              f"planted caught {sum(not a['claims'][c['id']]['supported'] for c in planted)} of {len(planted)}  "
              f"reasons covered {given.count('covered')} of {len(given)}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("dev", "split-test", "test", "compare", "small-items", "small-test"))
    parser.add_argument("--max-calls", type=int, default=None, help="stop after this many new calls")
    parser.add_argument("--workers", type=int, default=3, help="polls at the same time")
    parser.add_argument("--round", type=int, choices=sorted(LABELS), default=1, help="labelling round of the test reports")
    args = parser.parse_args(argv)
    if args.command.startswith("small-"):
        return small(args.command, load_config())
    labels, prefix, seed = LABELS[args.round], f"round{args.round}_" if args.round > 1 else "", SEED + args.round - 1
    if args.command in ("test", "compare") and not labels.exists():
        print(f"error: label the items first; {labels.relative_to(REPO_ROOT)} is missing", file=sys.stderr)
        return 2
    if args.command == "compare":
        print(json.dumps(compare(_load(f"{prefix}items.json"), json.loads(labels.read_text(encoding="utf-8")),
                                 _load(f"{prefix}test_answers.json")), indent=2, ensure_ascii=False))
        return 0

    settings = load_config()
    llm = settings.judge.as_llm(settings.llm)
    which = "dev" if args.command == "dev" else "test"
    data = load_views(which, settings)
    try:
        transport = CountedTransport(make_transport(llm), OUT / "calls.jsonl", settings.judge.max_calls, args.max_calls)
        client = LLMClient(llm, transport, cache_dir=OUT / ".llm_cache")
        planted = planted_per_poll(list(data), PLANTED[which], seed)
        if args.command == "split-test":
            skip = used_items(_load("items.json"), _load("test_claims.json")) if args.round > 1 else set()
            claims = _each(lambda pid: split_poll(client, *data[pid], planted[pid], seed, skip), list(data), args.workers)
            _save(f"{prefix}test_claims.json", claims)
            _save(f"{prefix}items.json", sample_items(claims, {pid: v for pid, (_, v) in data.items()}, seed, skip))
            return 0
        # The test claims are fixed before labelling; splitting again could change their ids.
        fixed = _load(f"{prefix}test_claims.json") if which == "test" else None

        def whole_poll(pid: str) -> tuple[list[dict], dict]:
            claims = fixed[pid] if fixed else split_poll(client, *data[pid], planted[pid])
            return claims, judge_poll(client, *data[pid], claims)

        done = _each(whole_poll, list(data), args.workers)
        claims, answers = ({pid: pair[k] for pid, pair in done.items()} for k in (0, 1))
        if which == "dev":
            _save("dev_claims.json", claims)
        _save(f"{prefix if which == 'test' else ''}{which}_answers.json", answers)
    except LLMError as err:
        print(f"stopped: {err}", file=sys.stderr)
        return 1
    print_scores(claims, answers)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
