"""Full test of the LLM judge (spec §22). SCORER SIDE ONLY. Makes at most ``MAX_CALLS`` LLM calls.

    python -m eval.run_all --unseen --systems single --runs 1 --fresh-cache --out results/judge-full-reports
    python -m eval.judge_full items     # split the summaries, list the reasons, print 70 items to label
    python -m eval.judge_full test      # judge and compare; refused until every item is labelled

Labels go in ``eval/judge_labels_full.json``: ``{item key: true or false}``. Everything else is kept in
``results/judge-full``. Neither the labeller's text nor the judge's calls say which items are planted.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from eval.build_unseen import check_lock, unseen_settings
from eval.judge import (
    CountedTransport, View, _each, faithfulness_call, reasons_call, split_call, stated_call, views_of,
)
from pipeline.config import REPO_ROOT, Settings, load_config
from pipeline.llm import LLMClient, LLMError, Transport, make_transport
from pipeline.loader import list_poll_ids, load_poll
from pipeline.prepare import prepare
from schema.report import PollInput, Report

OUT = REPO_ROOT / "results" / "judge-full"
REPORTS = REPO_ROOT / "results" / "judge-full-reports" / "single"
LABELS = REPO_ROOT / "eval" / "judge_labels_full.json"
SEED = 22
WORKERS = 5
# The test's rules, fixed before the reports existed: not settings, never tuned.
MAX_CALLS = 120
RULES = {
    "faithfulness": {"planted": 12, "real": 28, "min_valid": 9, "max_missed": 2, "min_agreed": 34},
    "coverage": {"planted": 10, "real": 20, "min_valid": 8, "max_missed": 2, "min_agreed": 25},
}
Data = dict[str, tuple[PollInput, list[View]]]


def load_data(settings: Settings) -> Data:
    """The 12 polls with the views of their fresh reports. Reads no key."""
    check_lock()
    settings = unseen_settings(settings=settings)
    out = {}
    for pid in list_poll_ids(settings):
        poll = load_poll(pid, settings)
        report = Report.model_validate_json((REPORTS / f"{pid}_run1.json").read_text(encoding="utf-8"))
        out[pid] = poll, views_of(report, prepare(poll, settings.pipeline, settings.scrub).scrubbed)
    return out


def _same(text: str) -> str:
    return " ".join(text.lower().split()).rstrip(".")


def draw(measure: str, texts: dict[str, dict[str, list[str]]], views: dict[str, list[View]]) -> tuple[dict, list[dict]]:
    """All rows to judge (per poll) and the items to label.

    ``texts`` holds the claims or reasons of every view. Planted ones are spread over the polls,
    and no text is drawn twice, so the labeller can't meet a planted copy beside its original.
    """
    rule = RULES[measure]
    rng = random.Random(f"{SEED}:{measure}")
    options = {}
    for pid in sorted(texts):
        found = [(to.id, text) for to in views[pid] for source in views[pid]
                 if to.id != source.id and to.sub_issue == source.sub_issue
                 for text in texts[pid][source.id]
                 if _same(text) not in {_same(t) for t in texts[pid][to.id]}]
        options[pid] = rng.sample(found, len(found))
    planted: list[tuple[str, str, str]] = []
    used: set[tuple[str, str]] = set()
    order = rng.sample(sorted(options), len(options))
    while len(planted) < rule["planted"] and any(options.values()):
        for pid in order:
            while options[pid] and len(planted) < rule["planted"]:
                to, text = options[pid].pop()
                if (pid, _same(text)) not in used:
                    used.add((pid, _same(text)))
                    planted.append((pid, to, text))
                    break
    if len(planted) < rule["planted"]:
        raise ValueError(f"{measure}: only {len(planted)} of {rule['planted']} errors can be planted")

    rows: dict[str, list[dict]] = {}
    for pid, by_view in texts.items():
        part = []
        for view in views[pid]:
            mixed = [(t, False) for t in by_view[view.id]] + [(t, True) for p, to, t in planted if (p, to) == (pid, view.id)]
            rng.shuffle(mixed)
            part += [{"view": view.id, "claim": t, "planted": p} for t, p in mixed]
        rows[pid] = [{"id": f"{measure[0]}{i}", **row} for i, row in enumerate(part, 1)]

    items = [{"key": f"{pid}:{r['id']}", "measure": measure, "poll": pid, **r} for pid, part in rows.items() for r in part]
    by_place: dict[tuple[str, str], list[dict]] = {}
    for item in rng.sample(items, len(items)):
        if not item["planted"]:
            by_place.setdefault((item["poll"], item["view"]), []).append(item)
    chosen, groups = set(), list(by_place.values())
    n = 0
    while n < rule["real"] and any(groups):
        for group in groups:
            while group and n < rule["real"]:
                item = group.pop()
                if (item["poll"], _same(item["claim"])) not in used:
                    used.add((item["poll"], _same(item["claim"])))
                    chosen.add(item["key"])
                    n += 1
                    break
    if n < rule["real"]:
        raise ValueError(f"{measure}: only {n} of {rule['real']} real items")
    return rows, [i for i in items if i["planted"] or i["key"] in chosen]


def labelling_text(items: Sequence[dict], data: Data) -> str:
    """What the labeller reads, grouped by view. Leaves out the view's label and never says what is planted."""
    out = []
    for measure in RULES:
        out.append(f"##### {measure}")
        last = None
        for i in (i for i in items if i["measure"] == measure):
            poll, views = data[i["poll"]]
            view = next(v for v in views if v.id == i["view"])
            if last != (i["poll"], i["view"]):
                last = i["poll"], i["view"]
                out.append(f"\n== {i['poll']} {view.id} | {view.topic}")
                out += ([f"  - {r}: {t}" for r, t in view.responses.items()] if measure == "faithfulness"
                        else [f"  Summary: {view.summary}"])
            out.append(f"  [{i['key']}] {i['claim']}")
    return "\n".join(out)


def kappa(pairs: Sequence[tuple[bool, bool]]) -> float | None:
    n = len(pairs)
    a, b = sum(x for x, _ in pairs) / n, sum(y for _, y in pairs) / n
    chance = a * b + (1 - a) * (1 - b)
    return None if chance == 1 else round((sum(x == y for x, y in pairs) / n - chance) / (1 - chance), 2)


def compare(measure: str, items: Sequence[dict], labels: dict[str, bool], answers: dict[str, dict[str, bool]]) -> dict:
    """One measure against the labels, with the pass mark of spec §22."""
    rule = RULES[measure]
    rows = [{**i, "label": labels[i["key"]], "judge": answers[i["poll"]][i["id"]]}
            for i in items if i["measure"] == measure]
    errors = [r for r in rows if r["planted"] and not r["label"]]
    missed = sum(r["judge"] for r in errors)
    agreed = sum(r["judge"] == r["label"] for r in rows)
    real = [r for r in rows if not r["planted"]]
    passed = missed <= rule["max_missed"] and agreed >= rule["min_agreed"]
    return {"result": "inconclusive" if len(errors) < rule["min_valid"] else "pass" if passed else "fail",
            "agreed": agreed, "items": len(rows), "kappa": kappa([(r["label"], r["judge"]) for r in rows]),
            "planted_errors": len(errors), "planted_missed": missed,
            "agreed_real": f"{sum(r['judge'] == r['label'] for r in real)} of {len(real)}",
            "real_labelled_no": sum(not r["label"] for r in real),
            "disagreements": [r for r in rows if r["judge"] != r["label"]]}


def scores(rows: dict[str, list[dict]], answers: dict[str, dict[str, bool]], views: dict[str, list[View]]) -> dict:
    """The judge's score over every real row; the largest view of each sub-issue against the smaller ones."""
    parts: dict[str, list[bool]] = {"all": [], "largest_views": [], "smaller_views": []}
    for pid, part in rows.items():
        by_id = {v.id: v for v in views[pid]}
        for r in part:
            if r["planted"]:
                continue
            view = by_id[r["view"]]
            rivals = [v for v in views[pid] if v.sub_issue == view.sub_issue]
            size = max(len(v.responses) for v in rivals)
            yes = answers[pid][r["id"]]
            parts["all"].append(yes)
            if len(rivals) > 1:
                parts["largest_views" if len(view.responses) == size else "smaller_views"].append(yes)
    return {name: f"{sum(v)} of {len(v)}" for name, v in parts.items()}


def agreement(items: Sequence[dict], labels: dict[str, bool], others: dict[str, bool]) -> dict:
    """How often two sets of labels agree, per measure, with the items they differ on."""
    out = {}
    for measure in RULES:
        keys = [i["key"] for i in items if i["measure"] == measure]
        pairs = [(labels[k], others[k]) for k in keys]
        out[measure] = {"agreed": f"{sum(a == b for a, b in pairs)} of {len(pairs)}", "kappa": kappa(pairs),
                        "differ": {k: labels[k] for k in keys if labels[k] != others[k]}}
    return out


def agree(path: Path) -> int:
    """Compare a new file of labels for the same items with the first labels and the judge. No LLM call."""
    def load(p: Path) -> Any:
        return json.loads(p.read_text(encoding="utf-8"))

    items, new = load(OUT / "items.json"), load(path)
    if {i["key"] for i in items} != set(new) or not all(isinstance(v, bool) for v in new.values()):
        print("error: the file must label exactly the drawn items, each true or false", file=sys.stderr)
        return 2
    judge = {}
    for measure, field in (("faithfulness", "supported"), ("coverage", "stated")):
        answers = load(OUT / f"{measure}_answers.json")
        judge |= {i["key"]: answers[i["poll"]][i["id"]][field] for i in items if i["measure"] == measure}
    print(json.dumps({"with the first labels": agreement(items, new, load(LABELS)),
                      "with the judge": agreement(items, new, judge)}, indent=2))
    return 0


def main(argv: Sequence[str] | None = None, transport: Transport | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("items", "test", "agree"))
    parser.add_argument("--labels", type=Path, help="agree: a JSON file {item key: true or false}")
    args = parser.parse_args(argv)
    command = args.command
    if command == "agree":
        if args.labels is None:
            parser.error("agree needs --labels")
        return agree(args.labels)

    def load(path: Path) -> Any:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def save(name: str, value: Any) -> None:
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / name).write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")

    labels, items = load(LABELS), load(OUT / "items.json")
    if command == "test" and (not items or {i["key"] for i in items} != set(labels)):
        print("error: label exactly the drawn items first", file=sys.stderr)
        return 2
    if command == "items" and items:
        print("error: the items are already drawn; the test runs once", file=sys.stderr)
        return 2

    settings = load_config()
    llm = settings.judge.as_llm(settings.llm)
    data = load_data(settings)
    views = {pid: v for pid, (_, v) in data.items()}
    client = LLMClient(llm, CountedTransport(transport or make_transport(llm), OUT / "calls.jsonl", MAX_CALLS),
                       cache_dir=OUT / ".llm_cache")
    try:
        if command == "items":
            texts = _each(lambda pid: (split_call(client, *data[pid]), reasons_call(client, *data[pid])),
                          list(data), WORKERS)
            drawn = {m: draw(m, {pid: pair[k] for pid, pair in texts.items()}, views) for k, m in enumerate(RULES)}
            items = [i for _, part in drawn.values() for i in part]
            save("rows.json", {m: rows for m, (rows, _) in drawn.items()})
            save("items.json", items)
            print(labelling_text(items, data))
            return 0
        rows = load(OUT / "rows.json")

        def judge_poll(pid: str) -> tuple[dict, dict]:
            # A view without claims or reasons has nothing to judge.
            return tuple(call([v for v in views[pid] if any(r["view"] == v.id for r in rows[m][pid])], rows[m][pid])
                         if rows[m][pid] else {}
                         for m, call in (("faithfulness", lambda vs, rs: faithfulness_call(client, data[pid][0], vs, rs)),
                                         ("coverage", lambda vs, rs: stated_call(client, vs, rs))))

        done = _each(judge_poll, list(data), WORKERS)
    except LLMError as err:
        print(f"stopped: {err}", file=sys.stderr)
        return 1
    result = {}
    for k, (measure, field) in enumerate((("faithfulness", "supported"), ("coverage", "stated"))):
        full = {pid: pair[k] for pid, pair in done.items()}
        save(f"{measure}_answers.json", full)
        yes = {pid: {i: a[field] for i, a in part.items()} for pid, part in full.items()}
        result[measure] = compare(measure, items, labels, yes)
        if result[measure]["result"] == "pass":  # otherwise its scores are not used
            result[measure]["scores_unconfirmed"] = scores(rows[measure], yes, views)
    save("comparison.json", result)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
