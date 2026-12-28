"""Measure the names call on every eval poll (spec §16). SCORER SIDE ONLY. Makes one LLM call per poll.

    python -m eval.check_names                 # all 23 polls and the made-up responses
    python -m eval.check_names --dev           # the 5 dev polls and the made-up responses: use this to tune the prompt

The expected names are in ``eval/names_expected.json``. The prompt is never
tuned on the locked polls. A name is missed if it is still in the text the
writing call would see. A wrong removal is a removed word that isn't part of an
expected name. The responses are synthetic, so names are printed.
"""

from __future__ import annotations

import argparse
import json
import re
from concurrent.futures import ThreadPoolExecutor

from eval.build_unseen import unseen_settings
from eval.second_writer import ROOT as SECOND_ROOT
from pipeline import find_names
from pipeline.config import REPO_ROOT, load_config
from pipeline.llm import LLMClient, Usage
from pipeline.loader import list_poll_ids, load_poll
from pipeline.prepare import prepare
from pipeline.seeds import base_seed_for
from pipeline.single import NAMES_SEED_OFFSET
from schema.report import PollInput

EXPECTED = REPO_ROOT / "eval" / "names_expected.json"
MAX_WRONG = 2  # over all polls, set before the first run


def words(names) -> set[str]:
    return {w.lower() for name in names for w in re.findall(r"\w+", name)}


def score(names: find_names.Names, texts: list[str], expected: list[str], optional: list[str]) -> tuple[list, list]:
    """Expected names still in the cleaned text, and removed words that aren't expected."""
    cleaned = [names.clean(t) for t in texts]
    missed = [n for n in expected if any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", t)
                                         for w in n.split() for t in cleaned)]
    wrong = sorted(w for w in names.words if not words([w]) <= words([*expected, *optional]))
    return missed, wrong


def polls(dev_only: bool) -> list[PollInput]:
    cfg = load_config()
    sets = [cfg] if dev_only else [cfg, unseen_settings(settings=cfg), unseen_settings(SECOND_ROOT, cfg)]
    return [load_poll(pid, s) for s in sets for pid in list_poll_ids(s)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dev", action="store_true", help="only the dev polls and the made-up responses")
    args = parser.parse_args()
    cfg = load_config()
    key = json.loads(EXPECTED.read_text(encoding="utf-8"))
    made_up = key["made_up"]
    todo = polls(args.dev)
    todo.append(PollInput(poll_id="made_up", question=made_up["question"], responses=[
        {"id": f"r{i:02d}", "text": t} for i, t in enumerate(made_up["responses"], 1)]))
    client = LLMClient(cfg.llm)

    def check(poll: PollInput):
        prepared, usage = prepare(poll, cfg.pipeline, cfg.scrub), Usage()
        names = find_names.run(client, usage, prepared=prepared, seed=base_seed_for(poll.poll_id) + NAMES_SEED_OFFSET)
        expected = made_up["expected"] if poll.poll_id == "made_up" else key["polls"].get(poll.poll_id, [])
        missed, wrong = score(names, [prepared.scrubbed[r] for r in prepared.kept_ids], expected,
                              key["optional"].get(poll.poll_id, []))
        return poll.poll_id, len(expected), missed, wrong, usage

    with ThreadPoolExecutor(cfg.eval.workers) as pool:
        rows = list(pool.map(check, todo))
    for pid, n, missed, wrong, usage in rows:
        print(f"{pid:26} expected {n}  missed {missed or '-'}  wrongly removed {wrong or '-'}  {usage.latency_s:.1f}s")
    real = [r for r in rows if r[0] != "made_up"]
    n_missed, n_wrong = sum(len(r[2]) for r in real), sum(len(r[3]) for r in real)
    passed = n_missed == 0 and n_wrong <= MAX_WRONG
    print(f"\n{len(real)} polls: {sum(r[1] for r in real)} names, {n_missed} missed, {n_wrong} wrongly removed "
          f"(pass: 0 missed, at most {MAX_WRONG} wrong): {'PASS' if passed else 'FAIL'}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
