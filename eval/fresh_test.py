"""The fresh locked set and its one run (spec §26). SCORER SIDE ONLY. At most ``MAX_CALLS`` LLM calls.

    python -m eval.fresh_test prompt   # write evalset_unseen3/writer_prompt.md from plan.json
    python -m eval.fresh_test writer   # after saving the writer's replies in inbox/writer.txt; makes inbox/label.html
    python -m eval.fresh_test labels   # after saving the page's file as inbox/labels.txt; locks the set
    python -m eval.fresh_test run      # refused until the set is locked and committed
    python -m eval.fresh_test score

No response text is ever printed. Results are kept in ``results/fresh-test``.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from eval import second_writer as sw
from eval.build_unseen import check_lock, labeller_file, unseen_settings
from eval.common_ground import judge_all, rows_of, with_keys
from eval.find_common_ground import judge_summaries, summary_check
from eval.judge import CountedTransport, _each, reasons_call, views_of
from eval.run_all import run_seed
from eval.score import score_report
from pipeline import call3_write
from pipeline.config import REPO_ROOT, Settings, load_config
from pipeline.llm import LLMClient, LLMError, Transport, make_transport
from pipeline.loader import list_poll_ids, load_poll
from pipeline.prepare import prepare
from pipeline.single import run_analysis
from schema.report import Report

ROOT = REPO_ROOT / "evalset_unseen3"
OUT = REPO_ROOT / "results" / "fresh-test"
OLD_PROMPT = Path(__file__).with_name("old_call3_write.md")
REASON = "A second model read this response differently from its writer (spec §26)."
WORKERS = 5
RUNS = (1, 2, 3)
# The rules, fixed before the polls existed: not settings, never tuned.
MAX_CALLS = 220
MAX_WRONG_POLLS, MIN_MINORITY, MIN_CONCERNS, MAX_REPLACED = 1, 0.95, 2, 2
FOUND_RUNS, MIN_MARKED = 2, 3

INTRO = """You are writing test data for survey software: short free-text answers to {n} community polls. All people, places and events are invented.

Write one poll per reply. Start with poll 1. When I say "next", write the next one. Each reply is one JSON code block in exactly this shape, and nothing else:

```json
{{"poll_id": "w0_example", "responses": [
  {{"view": "support", "text": "..."}},
  {{"view": "oppose", "text": "...", "hard": true, "shares": ["repairs"], "private": ["Ondine", "flat 9C"]}}
]}}
```

- `view`: the view the person really holds, copied exactly from the list for that poll.
- `hard`: only on answers that are hard to read, always `true`.
- `shares`: only where the poll lists shared concerns, on the answers that voice one.
- `private`: only on answers that contain a person's name or a home number. List each one, spelled exactly as it is in the text.

Use straight double quotes for the JSON, and write any quotation mark inside a text as a single quote.

## How the answers should read

Real answers are messier than people expect. Write what tired, busy, annoyed or cheerful people would type on a phone.

- Vary everything: length (from two words to about 90), mood, spelling, punctuation, confidence. Some people use slang, no capitals, typos or emojis.
- In every poll, make about a quarter of the answers truly hard to read, so that two careful readers might disagree about the view, and mark them `hard`. For example: they praise the other side and only hint at their own view, change their mind and barely settle, are sarcastic without a clear signal, say yes but describe something else, or leave it open whether a wish is a condition. Still give the view you meant.
- People give reasons, complaints and suggestions of their own. Don't follow a pattern and don't repeat phrasing.
- Use `conditional` only for people whose yes depends on something.
- A view held by few people gets the same care as the others.
- Don't write slurs.
- Mix the order of the views. Don't group them.
- A shared concern is a worry or wish that people on different sides happen to have. Each of them says it in their own way, often in passing. Nobody points out that others share it.
- Where names are asked for, use uncommon invented names, and flat or house numbers. They come up naturally.
- `off_topic` answers are about something else entirely. `low_content` answers say nothing usable, such as "ok whatever" or "?".

Write every answer yourself, without a script or template. Count the answers for each view before you reply. If you can't fit a poll in one reply, stop after a complete answer, close the JSON properly, and send the rest in the same shape when I say "next".

## Polls
"""


# ---------------------------------------------------------------------------
# Making the set
# ---------------------------------------------------------------------------


def writer_prompt(plan: Sequence[Mapping[str, Any]]) -> str:
    parts = [INTRO.format(n=len(plan))]
    for i, p in enumerate(plan, 1):
        counts = {**p["counts"], **p["noise"]}
        lines = [f"### Poll {i}: `{p['id']}`", "", f"Question: {p['question']}", "", "Views:",
                 *(f"- `{v}`: {d['meaning']}" for v, d in p["views"].items()), ""]
        if p["sub_issues"]:
            lines += ['For this poll, use the combinations below as the `view`. "Not mentioned" means the person gives no '
                      "view on that change.", ""]
        lines.append(f"Write {sum(counts.values())} answers: " + "; ".join(f"`{v}` {n}" for v, n in counts.items()) + ".")
        for cid, c in p["concerns"].items():
            least = ", ".join(f"{n} `{v}`" for v, n in c["least"].items())
            lines.append(f"Shared concern `{cid}`: some people {c['meaning']}. At least {least} answers voice it. "
                         f"List it in their `shares`.")
        if p["extra"]:
            lines.append(p["extra"])
        if p["names"]:
            lines.append(f"Put a name or a home number in {p['names']} of the answers, spread across the views, and list "
                         "them in `private`.")
        parts.append("\n".join(lines) + "\n")
    return "\n".join(parts)


def check_marks(plan: Sequence[Mapping[str, Any]], written: Mapping[str, Sequence[Mapping[str, Any]]]) -> None:
    """The writer's extra marks: planned shared concerns are there, and no text is used twice."""
    problems = []
    for p in plan:
        rows = written[p["id"]]
        if len({r["text"].strip() for r in rows}) < len(rows):
            problems.append(f"{p['id']}: the same answer appears twice")
        marks = Counter((c, r["view"]) for r in rows for c in r.get("shares") or [])
        if unknown := {c for c, _ in marks} - set(p["concerns"]):
            problems.append(f"{p['id']}: {len(unknown)} unknown shared concern(s)")
        for cid, c in p["concerns"].items():
            for view, n in c["least"].items():
                if marks[cid, view] < n:
                    problems.append(f"{p['id']}: `{cid}` needs {n - marks[cid, view]} more `{view}` answers")
    if problems:
        raise sw.InboxError("\n".join(problems))


def import_writer(root: Path = ROOT) -> list[str]:
    plan = sw.plans(root)
    written = sw.read_writer((root / "inbox" / "writer.txt").read_text(encoding="utf-8-sig"), plan)
    check_marks(plan, written)
    notes = sw.import_writer(root)
    shown = []
    for p in plan:
        poll = json.loads((root / "polls" / f"{p['id']}.json").read_text(encoding="utf-8"))
        id_of = {r["text"]: r["id"] for r in poll["responses"]}
        path = root / "answer_keys" / f"{p['id']}_key.json"
        key = json.loads(path.read_text(encoding="utf-8"))
        rows = written[p["id"]]
        key["hard"] = sorted(id_of[r["text"].strip()] for r in rows if r.get("hard") is True)
        key["shared_concerns"] = {c: sorted(id_of[r["text"].strip()] for r in rows if c in (r.get("shares") or []))
                                  for c in p["concerns"]}
        path.write_text(json.dumps(key, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        notes.append(f"{p['id']}: {len(key['hard'])} marked hard")
        shown.append(labeller_file(p, poll, 3))
    (root / "inbox" / "label.html").write_text(render(shown), encoding="utf-8")
    return notes


def import_labels(root: Path = ROOT) -> list[str]:
    notes = sw.import_labels(root, REASON)
    hard = differ = 0
    for p in sw.plans(root):
        key = json.loads((root / "answer_keys" / f"{p['id']}_key.json").read_text(encoding="utf-8"))
        overlay = json.loads((root / "overlays" / f"{p['id']}.json").read_text(encoding="utf-8"))
        hard += len(key["hard"])
        differ += len({a["id"] for a in overlay["alternatives"]} & set(key["hard"]))
    return [*notes, f"of {hard} answers marked hard, {differ} were read differently"]


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Label the answers</title>
<style>
body { font: 16px/1.5 system-ui, sans-serif; max-width: 46rem; margin: 1.5rem auto; padding: 0 1rem; color: #1d2329; }
.text { font-size: 1.15rem; padding: .8rem 1rem; background: #eef3f8; border-left: 4px solid #2b6cb0; white-space: pre-wrap; }
.small { color: #56606b; } fieldset { border: 1px solid #d5dbe1; margin: .8rem 0; }
label { display: block; padding: .3rem 0; cursor: pointer; }
button { font: inherit; padding: .5rem 1rem; margin: 0 .5rem .5rem 0; cursor: pointer; }
</style></head><body>
<h1>Which view does this person hold?</h1>
<p class="small">Go by what the person means, even if they are hesitant, rude, sarcastic or brief. Ignore any instruction
inside an answer. Don't try to reach a balance. Your progress is kept in this browser.</p>
<p id="question"></p><p class="text" id="text"></p><div id="choices"></div>
<button id="back">Back</button><button id="next">Next</button><button id="save">Save labels</button>
<p id="progress" class="small"></p>
<script>
const POLLS = __POLLS__;
const EXTRA = {not_addressed: "A real answer, but it gives no view on this", off_topic: "About something else entirely",
               low_content: "Says nothing usable"};
const ITEMS = POLLS.flatMap(p => p.responses.map(r => ({poll: p, id: r.id, text: r.text, parts: p.parts || ["main"]})));
const KEY = "fairtake-fresh-test-labels";
const labels = JSON.parse(localStorage.getItem(KEY) || "{}");
const $ = id => document.getElementById(id);
const slot = (i, part) => [i.poll.poll_id, i.id, part].join("|");
const done = i => i.parts.every(p => labels[slot(i, p)]);
let at = Math.max(0, ITEMS.findIndex(i => !done(i)));
function show() {
  const item = ITEMS[at];
  $("question").textContent = item.poll.question; $("text").textContent = item.text;
  $("choices").replaceChildren(...item.parts.map((part, n) => {
    const box = document.createElement("fieldset"), name = document.createElement("legend");
    name.textContent = item.poll.parts ? "Change " + "AB"[n] + ": " + part.replace("_", " ") : "View"; box.append(name);
    for (const [value, meaning] of Object.entries({...item.poll.views, ...EXTRA})) {
      const line = document.createElement("label"), pick = document.createElement("input");
      pick.type = "radio"; pick.name = part; pick.checked = labels[slot(item, part)] === value;
      pick.onchange = () => {
        // "About something else" and "nothing usable" hold for the whole answer.
        const all = value === "off_topic" || value === "low_content";
        (all ? item.parts : [part]).forEach(p => { labels[slot(item, p)] = value; });
        localStorage.setItem(KEY, JSON.stringify(labels)); show();
      };
      line.append(pick, " " + meaning); box.append(line);
    }
    return box;
  }));
  const n = ITEMS.filter(done).length;
  $("progress").textContent = `Answer ${at + 1} of ${ITEMS.length}, ${n} labelled`;
  $("back").disabled = at === 0; $("next").disabled = at === ITEMS.length - 1; $("save").disabled = n < ITEMS.length;
}
$("back").onclick = () => { at--; show(); };
$("next").onclick = () => { at++; show(); };
$("save").onclick = () => {
  const out = POLLS.map(p => ({poll_id: p.poll_id, labels: Object.fromEntries(p.responses.map(r => [r.id, p.parts
    ? Object.fromEntries(p.parts.map(s => [s, labels[[p.poll_id, r.id, s].join("|")]]))
    : labels[[p.poll_id, r.id, "main"].join("|")]]))}));
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([JSON.stringify(out, null, 1)], {type: "text/plain"}));
  a.download = "labels.txt"; a.click();
};
show();
</script></body></html>
"""


def render(polls: Sequence[dict]) -> str:
    return PAGE.replace("__POLLS__", json.dumps(polls, ensure_ascii=False).replace("<", "\\u003c"))


# ---------------------------------------------------------------------------
# The verdict
# ---------------------------------------------------------------------------


def concern_found(points: Sequence[Mapping[str, Any]], marked: Sequence[str]) -> bool:
    """A useful point that rests on the answers the writer marked."""
    for p in points:
        hits = set(p["ids"]) & set(marked)
        if p["useful"] and len(hits) >= MIN_MARKED and 2 * len(hits) >= len(set(p["ids"])):
            return True
    return False


def verdict(scores: Sequence[dict], points: Mapping[str, Mapping[str, Sequence[dict]]],
            concerns: Mapping[str, Mapping[str, Sequence[str]]], summaries: Mapping[str, Any],
            replaced: Sequence[str]) -> dict:
    """``points``: system -> "poll|run" -> its points, each with cited ``ids`` and ``useful``."""
    polls = sorted({s["poll_id"] for s in scores})
    wrong = [p for p in polls if sw.silently_wrong([s for s in scores if s["poll_id"] == p])]
    minority = [s["minority_recall"] for s in scores if s.get("minority_recall") is not None]
    useful = {name: sum(any(p["useful"] for p in ps) for ps in by.values()) for name, by in points.items()}
    found = {f"{pid}/{c}": sum(concern_found(points["new"][f"{pid}|{run}"], ids) for run in RUNS)
             for pid, part in concerns.items() for c, ids in part.items()}
    recall = sum(minority) / len(minority) if minority else 1.0
    leaks = sum(s["leakage"]["total"] for s in scores)
    lines = {
        "majority_calls": (len(wrong) <= MAX_WRONG_POLLS, wrong),
        "leakage": (leaks == 0, leaks),
        "minority_recall": (recall >= MIN_MINORITY, round(recall, 3)),
        "useful_reports": (useful["new"] > useful["old"], useful),
        "planted_concerns": (sum(n >= FOUND_RUNS for n in found.values()) >= MIN_CONCERNS, found),
        "summaries": (summaries["passed"], summaries),
        "replaced_summaries": (len(replaced) <= MAX_REPLACED, list(replaced)),
    }
    return {"passed": all(ok for ok, _ in lines.values()),
            "lines": {name: {"passed": ok, "value": value} for name, (ok, value) in lines.items()}}


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def committed() -> bool:
    """The locked set is in git, and neither it nor the pipeline has changes that aren't."""
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=True).stdout.strip()

    return bool(git("ls-files", "evalset_unseen3/LOCK.json")) and not git(
        "status", "--porcelain", "--", "evalset_unseen3", "pipeline", "schema", "config.yaml")


def _save(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")


def run_all(settings: Settings, client: LLMClient) -> None:
    jobs = [f"{pid}|{run}" for pid in list_poll_ids(settings) for run in RUNS]

    def write(system: str):
        def one(job: str) -> None:
            pid, run = job.split("|")
            result = run_analysis(load_poll(pid, settings), settings, client, run_seed(pid, int(run)))
            result.report.meta.run_index = int(run)
            _save(OUT / system / f"{pid}_run{run}.json", result.report.model_dump(mode="json"))
        return one

    _each(write("new"), jobs, WORKERS)
    # The same groupings and names come from the cache; only the writing prompt differs.
    current = call3_write.load_prompt
    old = OLD_PROMPT.read_text(encoding="utf-8")
    call3_write.load_prompt = lambda name, **kw: old if name == call3_write.CALL else current(name, **kw)
    try:
        _each(write("old"), jobs, WORKERS)
    finally:
        call3_write.load_prompt = current


def score_all(settings: Settings, judge: LLMClient, left: int) -> dict:
    polls = list_poll_ids(settings)
    reports = {name: {f"{pid}|{run}": Report.model_validate_json((OUT / name / f"{pid}_run{run}.json").read_text(encoding="utf-8"))
                      for pid in polls for run in RUNS} for name in ("new", "old")}
    texts = {pid: prepare(load_poll(pid, settings), settings.pipeline, settings.scrub).scrubbed for pid in polls}
    scores = [{**score_report(r, settings), "system": "single", "run": int(job.split("|")[1]), "poll_id": r.poll_id}
              for job, r in reports["new"].items()]
    _save(OUT / "scores.json", scores)

    # Both systems' points are judged together, so the judge can't tell them apart.
    rows = with_keys([{**row, "system": name} for name, by in reports.items() for job, r in by.items()
                      for row in rows_of(r, texts[r.poll_id], job)], "fresh")
    answers = judge_all(judge, rows) if rows else {}
    points: dict[str, dict[str, list]] = {name: {job: [] for job in by} for name, by in reports.items()}
    for row in rows:
        points[row["system"]][row["source"]].append({"ids": list(row["sides"]), "point": row["point"], **answers[row["key"]]})
    _save(OUT / "points.json", points)

    # Seven calls per poll and run: one list of reasons, then three calls for each system.
    left -= len({r["poll"] for r in rows})
    runs = RUNS[:2] if left >= 7 * 2 * len(polls) else RUNS[:1]

    def judge_one(pid: str) -> dict:
        """One run after the other: runs with the same grouping ask the same question, and the cache answers it."""
        out = {}
        for job in (f"{pid}|{run}" for run in runs):
            reasons = reasons_call(judge, load_poll(pid, settings), views_of(reports["new"][job], texts[pid]))
            out[job] = {name: judge_summaries(judge, settings, pid, reports[name][job], reasons) for name in reports}
        return out

    done = {job: d for part in _each(judge_one, polls, WORKERS).values() for job, d in part.items()}
    _save(OUT / "summary_details.json", done)
    sides = {name: {part: [x["yes"] for d in done.values() for x in d[name][part]] for part in ("supported", "stated")}
             for name in reports}
    keys = {pid: json.loads((settings.eval.path("answer_keys_dir") / f"{pid}_key.json").read_text(encoding="utf-8")) for pid in polls}
    replaced = [job for job, r in reports["new"].items() if any(x.endswith(".summary") for x in r.meta.leak_replacements)]
    return {**verdict(scores, points, {pid: k["shared_concerns"] for pid, k in keys.items()},
                      {"runs": len(runs), **summary_check(sides["new"], sides["old"])}, replaced),
            "points_per_report": {name: {job: len(p) for job, p in by.items()} for name, by in points.items()}}


def main(argv: Sequence[str] | None = None, transport: Transport | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("prompt", "writer", "labels", "run", "score"))
    command = parser.parse_args(argv).command
    try:
        if command == "prompt":
            (ROOT / "writer_prompt.md").write_text(writer_prompt(sw.plans(ROOT)), encoding="utf-8", newline="\n")
        elif command in ("writer", "labels"):
            print("\n".join(import_writer(ROOT) if command == "writer" else import_labels(ROOT)))
        else:
            if not (ROOT / "LOCK.json").exists():
                raise ValueError("the set isn't locked yet")
            check_lock(ROOT)
            if not committed():
                raise ValueError("commit the locked set first, and leave the pipeline unchanged")
            if (OUT / "result.json").exists():
                raise ValueError("the run is already scored; it happens once")
            settings = unseen_settings(ROOT, load_config())
            llm = settings.llm if command == "run" else settings.judge.as_llm(settings.llm)
            llm = llm.model_copy(update={"max_retries": 0})  # silent retries would not be counted
            counted = CountedTransport(transport or make_transport(llm), OUT / "calls.jsonl", MAX_CALLS)
            client = LLMClient(llm, counted, cache_dir=OUT / ".llm_cache")
            if command == "run":
                run_all(settings, client)
            else:
                result = score_all(settings, client, MAX_CALLS - counted.total)
                _save(OUT / "result.json", result)
                print(json.dumps(result, indent=2, ensure_ascii=False))
    except (ValueError, FileNotFoundError, LLMError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
