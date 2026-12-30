"""What one analysis costs, from the saved run on the fresh set (spec §28). Makes no LLM call.

    python -m eval.check_cost

Replays the 18 analyses of spec §26 from their cache, counting the tokens the provider reported
at the prices in ``config.yaml``. A call missing from the cache stops the script: it can't be billed.
Reads the polls and the saved reports, never the answer keys.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import mean

from eval.build_unseen import unseen_settings
from eval.fresh_test import OUT, ROOT, RUNS
from eval.run_all import run_seed
from pipeline.config import load_config
from pipeline.llm import LLMClient, LLMError
from pipeline.loader import list_poll_ids, load_poll
from pipeline.single import run_analysis
from schema.report import Report


class NoCalls:
    """A transport that refuses to send anything."""

    def __init__(self, provider: str):
        self.provider = provider

    def complete(self, **_):
        raise LLMError("not in the cache, and this script never makes a live call")


@dataclass(frozen=True)
class Cost:
    poll_id: str
    responses: int
    calls: int
    usd: float


def table(rows: Sequence[Cost]) -> str:
    lines = ["| Poll | Responses | LLM calls | Cost per analysis (USD) |", "|---|---|---|---|"]
    for pid in dict.fromkeys(r.poll_id for r in rows):
        mine = [r for r in rows if r.poll_id == pid]
        lines.append(f"| {pid} | {mine[0].responses} | {mean(r.calls for r in mine):.1f} | {mean(r.usd for r in mine):.5f} |")
    costs = [r.usd for r in rows]
    lines.append(f"| **All {len(rows)} analyses** | {mean(r.responses for r in rows):.0f} | {mean(r.calls for r in rows):.1f} "
                 f"| {mean(costs):.5f} ({min(costs):.5f} to {max(costs):.5f}) |")
    return "\n".join(lines)


def main() -> int:
    settings = unseen_settings(ROOT, load_config())
    client = LLMClient(settings.llm, NoCalls(settings.llm.provider), cache_dir=OUT / ".llm_cache")
    rows = []
    try:
        for pid in list_poll_ids(settings):
            poll = load_poll(pid, settings)
            for run in RUNS:
                report = run_analysis(poll, settings, client, run_seed(pid, int(run))).report
                saved = Report.model_validate_json((OUT / "new" / f"{pid}_run{run}.json").read_text(encoding="utf-8"))
                if report.sub_issues != saved.sub_issues:
                    raise ValueError(f"{pid} run {run}: the replay differs from the saved report")
                if report.meta.cost_usd is None:
                    raise ValueError("a model has no price in config.yaml (llm.prices)")
                rows.append(Cost(pid, len(poll.responses), report.meta.llm_calls, report.meta.cost_usd))
    except (LLMError, ValueError, FileNotFoundError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    print(table(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
