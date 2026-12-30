"""The analysis the app runs (spec §16): group with one call, write, review.

1. ``pipeline.grouping``: one LLM call groups the responses, exactly as in the
   unseen-poll test; code counts and makes the majority calls. Conditional views
   held by one person each are combined when there are several (spec §19).
2. ``pipeline.find_names``: one call lists the people named in the responses;
   code removes them from what Call 3 sees and blocks them in the report.
3. Call 3 writes the summaries and the common ground. Texts that repeat a
   respondent's wording are reworded once, on their own (spec §25).
4. Call 4 reviews the finished text for identifying details.

Four calls, or five when leaked wording has to be rewritten. Each response is
read once, so there is no check on how settled a result is: ``robust`` is null.

The returned trace holds each call's parsed output. It is for error analysis on
synthetic eval data only and must never be persisted for real polls.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pipeline import call3_write, call4_privacy, find_names
from pipeline.config import Settings
from pipeline.finalize import LeakChecker, find_leaks, finalize, too_few_report, user_visible_strings
from pipeline.grouping import (
    combine_single_conditions, count_groups, group_and_count, response_texts, without_names_in_ids,
)
from pipeline.llm import LLMClient, Usage
from pipeline.prepare import prepare
from pipeline.seeds import base_seed_for
from schema.report import Excluded, Meta, PollInput, Report

# Added to the base seed, and unchanged since the unseen-poll tests, so their cached answers can be replayed.
WRITE_SEED_OFFSET = 5
PRIVACY_SEED_OFFSET = 6
NAMES_SEED_OFFSET = 7


@dataclass
class PipelineResult:
    report: Report
    trace: dict[str, Any] = field(default_factory=dict)


def run_analysis(poll: PollInput, settings: Settings, client: LLMClient,
                 base_seed: int | None = None) -> PipelineResult:
    p = settings.pipeline
    seed = base_seed if base_seed is not None else base_seed_for(poll.poll_id)
    meta = Meta(mode="single", base_seed=seed)
    prepared = prepare(poll, p, settings.scrub)
    if prepared.status != "ok":
        return PipelineResult(too_few_report(poll.poll_id, prepared.n_received, prepared.n_received, Excluded(),
                                             poll.n_invited, meta, question=poll.question))
    usage = Usage()
    g = group_and_count(poll, prepared, settings, client, usage, seed)
    trace: dict[str, Any] = {"group": g.output.model_dump(mode="json")}
    all_texts = response_texts(prepared)
    names, checker = None, None
    if g.count.status == "ok":  # below the size gate nothing is written, so there is nothing to protect
        names = find_names.run(client, usage, prepared=prepared, seed=seed + NAMES_SEED_OFFSET)
        if names:
            g = count_groups(prepared, without_names_in_ids(g.output, names.in_id), settings)
        checker = LeakChecker(all_texts, poll.question, prepared.roster_names, p.leak_ngram, names)
        notes = g.placement.notes  # combining views starts from the repaired answer, but the repairs are still noted
        combined = combine_single_conditions(g, p.min_group, checker.leaks)
        if combined.sub_issues != g.output.sub_issues:
            g = count_groups(prepared, combined, settings)
            g.placement.notes = notes
    meta.notes = list(g.placement.notes)
    final_args = dict(
        poll_id=poll.poll_id, question=poll.question, count=g.count, sub_issues=g.placement.sub_issues,
        codebook=g.codebook, response_texts=all_texts, roster_names=prepared.roster_names,
        n_invited=poll.n_invited, settings=p, meta=meta, names=names,
    )

    if g.count.status != "ok":
        report = finalize(written=None, **final_args)
    else:
        # Call 3: write, without the names, then reword what leaks
        texts, sub_issues, codebook, n_removed = find_names.clean_for_writing(
            names, prepared.scrubbed, g.placement.sub_issues, g.codebook)
        if n_removed:
            meta.redactions = {"names": n_removed}
        write_args = dict(question=poll.question, sub_issues=sub_issues, codebook=codebook,
                          count=g.count, texts=texts, seed=seed + WRITE_SEED_OFFSET, min_group=p.min_group)
        written = call3_write.run(client, usage, **write_args)
        leaks = find_leaks(written, checker, names.clean)
        if leaks:
            trace["write_first"] = written.model_dump(mode="json")
            written = call3_write.rewrite(client, usage, question=poll.question, written=written, leaks=leaks,
                                          seed=seed + WRITE_SEED_OFFSET)
        trace["write"] = written.model_dump(mode="json")
        report = finalize(written=written, **final_args)

        # Call 4: privacy review of the report text only
        if p.privacy_review:
            flagged = call4_privacy.run(client, usage, strings=user_visible_strings(report),
                                        seed=seed + PRIVACY_SEED_OFFSET)
            trace["privacy_flagged"] = flagged
            if flagged:
                report = finalize(written=written, privacy_flagged=flagged, **final_args)

    report.meta.llm_calls = usage.n_calls
    report.meta.models = usage.models
    report.meta.cost_usd = usage.cost_usd
    report.meta.latency_s = usage.latency_s
    trace["calls"] = [c.__dict__ for c in usage.calls]
    return PipelineResult(report, trace)


def run(poll: PollInput, settings: Settings, client: LLMClient, base_seed: int | None = None):
    """Same shape as the baselines' ``run``, for ``eval.run_all --systems single``."""
    result = run_analysis(poll, settings, client, base_seed)
    return result.report, result.trace
