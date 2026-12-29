"""Make the local page for the judge pilot's hand labels (spec §20). No LLM calls.

    python -m eval.label_page     # after: python -m eval.judge split-test

Writes ``results/judge-pilot/labels.html``. The page never says which claims are
planted. It keeps its progress in the browser and saves ``judge_labels.json``,
which goes in ``eval/``.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from eval.judge import OUT, View, load_views
from pipeline.config import load_config
from schema.report import PollInput

CLAIM_CHOICES = [["supported", "Supported"], ["not_supported", "Not supported"]]
COVERAGE_CHOICES = [["covered", "Covered"], ["not_covered", "Not covered"], ["no_reason", "No reason given"]]


def page_items(items: Sequence[dict], data: dict[str, tuple[PollInput, list[View]]],
               claims: dict[str, list[dict]]) -> list[dict]:
    """What the page shows. Leaves out ``planted``: anyone can read a page's source."""
    out = []
    for item in items:
        poll, views = data[item["poll"]]
        view = next(v for v in views if v.id == item["view"])
        row = {"key": item["key"], "question": poll.question, "topic": view.topic, "view": view.label}
        if item["kind"] == "claim":
            row |= {"ask": "Does at least one of these responses say this, or clearly imply it?",
                    "help": "A fair paraphrase counts. Choose 'Not supported' if nobody says it, if it goes further than "
                            "what they wrote, or if it is only likely to be true.",
                    "text": next(c["claim"] for c in claims[item["poll"]] if c["id"] == item["id"]),
                    "responses": list(view.responses.values()), "choices": CLAIM_CHOICES}
        else:
            row |= {"ask": "Does the summary state this person's main reason?",
                    "help": "Look only at what they say about the topic above. A more general wording counts if they "
                            "would recognise their own point; words that are only related don't. Choose 'No reason "
                            "given' if they only state a position, or give reasons about another topic.",
                    "text": view.summary, "responses": [view.responses[item["id"].split("-", 1)[1]]],
                    "choices": COVERAGE_CHOICES}
        out.append(row)
    return out


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Judge pilot labels</title>
<style>
body { font: 16px/1.5 system-ui, sans-serif; max-width: 46rem; margin: 1.5rem auto; padding: 0 1rem; color: #1d2329; }
.text { font-size: 1.15rem; padding: .8rem 1rem; background: #eef3f8; border-left: 4px solid #2b6cb0; }
.small { color: #56606b; } li { margin: .35rem 0; }
button { font: inherit; padding: .5rem 1rem; margin: 0 .5rem .5rem 0; cursor: pointer; }
button[aria-pressed=true] { background: #2b6cb0; color: #fff; }
nav { position: sticky; top: 0; background: #fff; padding: .6rem 0; border-bottom: 1px solid #d5dbe1; }
</style></head><body>
<nav><div id="choices"></div><button id="back">Back</button><button id="next">Next</button>
<button id="save">Save labels</button> <span id="progress"></span></nav>
<main id="item"></main>
<script>
const ITEMS = __ITEMS__;
const KEY = "fairtake-judge-pilot-" + ITEMS.map(i => i.key).join();
const labels = JSON.parse(localStorage.getItem(KEY) || "{}");
let at = Math.max(0, ITEMS.findIndex(i => !labels[i.key]));
const $ = id => document.getElementById(id);
function el(tag, text, cls) {
  const e = document.createElement(tag); e.textContent = text; if (cls) e.className = cls; return e;
}
function show() {
  const item = ITEMS[at], main = $("item"), list = document.createElement("ul");
  item.responses.forEach(r => list.append(el("li", r)));
  main.replaceChildren(el("p", item.question, "small"), el("p", "Topic: " + item.topic, "small"),
    el("p", "View: " + item.view), el("h2", item.ask), el("p", item.help, "small"),
    el("p", item.text, "text"),
    el("h3", item.responses.length === 1 ? "Response" : "Responses behind this view"), list);
  $("choices").replaceChildren(...item.choices.map(([value, name]) => {
    const b = el("button", name);
    b.setAttribute("aria-pressed", labels[item.key] === value);
    b.onclick = () => { labels[item.key] = value; localStorage.setItem(KEY, JSON.stringify(labels)); show(); };
    return b;
  }));
  const done = ITEMS.filter(i => labels[i.key]).length;
  $("progress").textContent = `Item ${at + 1} of ${ITEMS.length}, ${done} labelled`;
  $("back").disabled = at === 0; $("next").disabled = at === ITEMS.length - 1;
  $("save").disabled = done < ITEMS.length;
}
function go(step) { at += step; show(); window.scrollTo(0, 0); }
$("back").onclick = () => go(-1);
$("next").onclick = () => go(1);
$("save").onclick = () => {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([JSON.stringify(labels, null, 2)], {type: "application/json"}));
  a.download = "judge_labels.json"; a.click();
};
show();
</script></body></html>
"""


def render(items: Sequence[dict]) -> str:
    return PAGE.replace("__ITEMS__", json.dumps(items).replace("<", "\\u003c"))


def main() -> int:
    items, claims = (json.loads((OUT / name).read_text(encoding="utf-8")) for name in ("items.json", "test_claims.json"))
    path = OUT / "labels.html"
    path.write_text(render(page_items(items, load_views("test", load_config()), claims)), encoding="utf-8")
    print(f"{len(items)} items: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
