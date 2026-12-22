"""Strong baseline (spec §7): one LLM call, then the pipeline's own counting code.

The model sees every prepared response at once and must place every response
id in a theme, in ``not_addressed`` or in an exclusion. Counts, ``kind`` and
``x_of_y`` then come from ``count_poll`` and ``finalize``, exactly as for the
pipeline. It has one coding pass, so ``robust`` is null, and no privacy review
call. The call itself is ``pipeline.grouping``, which the app's ``single`` mode
also uses.
"""

from __future__ import annotations

from pipeline.config import Settings
from pipeline.finalize import finalize, too_few_report
from pipeline.grouping import group_and_count, response_texts, run_meta, summaries_for
from pipeline.llm import LLMClient, Usage
from pipeline.prepare import prepare
from pipeline.seeds import base_seed_for, call_seeds
from schema.report import Excluded, Meta, PollInput, Report, StrongBaselineOutput, WriteOutput

SYSTEM = "strong"


def run(poll: PollInput, settings: Settings, client: LLMClient,
        base_seed: int | None = None) -> tuple[Report, StrongBaselineOutput | None]:
    """Returns the report and the parsed model output (None if the poll was too small)."""
    seed = base_seed if base_seed is not None else base_seed_for(poll.poll_id)
    prepared = prepare(poll, settings.pipeline, settings.scrub)
    if prepared.status != "ok":
        return too_few_report(poll.poll_id, prepared.n_received, prepared.n_received, Excluded(),
                              poll.n_invited, Meta(base_seed=seed), question=poll.question), None

    usage = Usage()
    g = group_and_count(poll, prepared, settings, client, usage, call_seeds(seed)["pass_a"])
    report = finalize(
        poll_id=poll.poll_id,
        question=poll.question,
        count=g.count,
        sub_issues=g.placement.sub_issues,
        codebook=g.codebook,
        written=WriteOutput(summaries=summaries_for(g.output.sub_issues, g.placement)),
        response_texts=response_texts(prepared),
        roster_names=prepared.roster_names,
        n_invited=poll.n_invited,
        settings=settings.pipeline,
        meta=run_meta(usage, seed, g.placement.notes),
    )
    return report, g.output
