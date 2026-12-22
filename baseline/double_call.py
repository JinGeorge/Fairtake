"""Double call (spec §7): the strong baseline twice, with a warning when the runs differ.

The first run is the report. A majority call is marked ``robust: false`` when
the second run gives a different kind or a different leading view. Views and
sub-issues have their own ids in each run, so they are matched by the responses
they share. No answer key is involved, so a product could do the same.

Evaluation only: the headline text is the first run's and does not mention the
warning. With the LLM cache on, the first run is the strong baseline's own run.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np
from scipy.optimize import linear_sum_assignment

from baseline import single_call
from pipeline.config import Settings
from pipeline.llm import LLMClient
from pipeline.seeds import base_seed_for
from schema.report import PollInput, Report, StrongBaselineOutput, SubIssueReport

SYSTEM = "double"
SECOND_SEED_OFFSET = 5  # clear of the seeds one run uses (base to base+2) and of the next eval run (base+10)

Members = Mapping[str, Sequence[str]]


def _members(sub: SubIssueReport) -> dict[str, list[str]]:
    return {t.stance_id: list(t.response_ids) for t in sub.themes}


def _match_views(first: Members, second: Members) -> tuple[dict[str, str], int]:
    """One-to-one match of the first run's views to the second's, and how many responses it covers."""
    a, b = list(first), list(second)
    if not a or not b:
        return {}, 0
    shared = np.array([[len(set(first[x]) & set(second[y])) for y in b] for x in a])
    rows, cols = linear_sum_assignment(shared, maximize=True)
    pairs = {a[r]: b[c] for r, c in zip(rows, cols) if shared[r, c] > 0}
    return pairs, int(shared[rows, cols].sum())


def _match_subs(first: Sequence[SubIssueReport], second: Sequence[SubIssueReport]) -> dict[str, SubIssueReport]:
    if len(first) == 1 and len(second) == 1:
        return {first[0].id: second[0]}
    if not first or not second:
        return {}
    overlap = np.array([[_match_views(_members(x), _members(y))[1] for y in second] for x in first])
    rows, cols = linear_sum_assignment(overlap, maximize=True)
    return {first[r].id: second[c] for r, c in zip(rows, cols) if overlap[r, c] > 0}


def _compared(sub: SubIssueReport, other: SubIssueReport | None) -> SubIssueReport:
    """``sub`` with ``robust`` set from the second run's version of it (None: the second run has none)."""
    def marks(same: bool, kind: str, other_kind: str | None) -> dict:
        alts = [other_kind] if other_kind and other_kind != kind else []
        return {"robust": same, "alt_kinds": alts}

    r = sub.stance_result
    o = other.stance_result if other else None
    same = False
    if other and o:
        pairs, _ = _match_views(_members(sub), _members(other))
        lead = pairs.get(r.stance_id) if r.stance_id else None
        same = r.kind == o.kind and lead == o.stance_id
    update: dict = {"stance_result": r.model_copy(update={
        **marks(same, r.kind, o.kind if o else None), "unsettled_by": None if same else ["labels"]})}

    g = sub.group_result
    if g is not None:
        og = other.group_result if other else None
        same_group = og is not None and (g.kind, g.group) == (og.kind, og.group)
        update["group_result"] = g.model_copy(update=marks(same_group, g.kind, og.kind if og else None))
    return sub.model_copy(update=update)


def compare(first: Report, second: Report) -> Report:
    """The first report, with every majority call marked by whether the second run agrees."""
    if first.status != "ok":
        return first
    others = _match_subs(first.sub_issues, second.sub_issues)
    a, b = first.meta, second.meta
    meta = a.model_copy(update={
        "llm_calls": a.llm_calls + b.llm_calls,
        "latency_s": None if a.latency_s is None or b.latency_s is None else round(a.latency_s + b.latency_s, 3),
        "cost_usd": None if a.cost_usd is None or b.cost_usd is None else round(a.cost_usd + b.cost_usd, 6),
    })
    subs = [_compared(s, others.get(s.id)) for s in first.sub_issues]
    return first.model_copy(update={"sub_issues": subs, "meta": meta})


def run(poll: PollInput, settings: Settings, client: LLMClient,
        base_seed: int | None = None) -> tuple[Report, dict[str, StrongBaselineOutput | None]]:
    seed = base_seed if base_seed is not None else base_seed_for(poll.poll_id)
    first, out1 = single_call.run(poll, settings, client, seed)
    if first.status != "ok":
        return first, {"first": out1, "second": None}
    second, out2 = single_call.run(poll, settings, client, seed + SECOND_SEED_OFFSET)
    return compare(first, second), {"first": out1, "second": out2}
