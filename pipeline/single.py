"""The app's default analysis (spec §16): group with one call, write, review.

1. ``pipeline.grouping``: one LLM call groups the responses, exactly as in the
   unseen-poll test; code counts and makes the majority calls.
2. Call 3 writes the summaries and the common ground.
3. Call 4 reviews the finished text for identifying details.

Three calls, or four when leaked wording has to be rewritten. Each response is
read once, so there is no check on how settled a result is: ``robust`` is null.
``run_analysis`` picks this or the full pipeline from ``pipeline.mode``.

As for the full pipeline, the trace is for synthetic eval data only.
"""

from __future__ import annotations

from typing import Any

from pipeline.config import Settings
from pipeline.finalize import too_few_report
from pipeline.grouping import group_and_count, response_texts
from pipeline.llm import LLMClient, Usage
from pipeline.prepare import prepare
from pipeline.run import PipelineResult, run_pipeline, write_and_review
from pipeline.seeds import base_seed_for, call_seeds
from schema.report import Excluded, Meta, PollInput


def run_single(poll: PollInput, settings: Settings, client: LLMClient,
               base_seed: int | None = None) -> PipelineResult:
    seed = base_seed if base_seed is not None else base_seed_for(poll.poll_id)
    meta = Meta(mode="single", base_seed=seed)
    prepared = prepare(poll, settings.pipeline, settings.scrub)
    if prepared.status != "ok":
        return PipelineResult(too_few_report(poll.poll_id, prepared.n_received, prepared.n_received, Excluded(),
                                             poll.n_invited, meta, question=poll.question))
    usage = Usage()
    g = group_and_count(poll, prepared, settings, client, usage, call_seeds(seed)["pass_a"])
    trace: dict[str, Any] = {"group": g.output.model_dump(mode="json")}
    meta.notes = list(g.placement.notes)
    final_args = dict(
        poll_id=poll.poll_id, question=poll.question, count=g.count, sub_issues=g.placement.sub_issues,
        codebook=g.codebook, response_texts=response_texts(prepared), roster_names=prepared.roster_names,
        n_invited=poll.n_invited, settings=settings.pipeline, meta=meta,
    )
    report = write_and_review(client, usage, trace, final_args, texts=prepared.scrubbed, withheld=(), seed=seed)
    return PipelineResult(report, trace)


def run_analysis(poll: PollInput, settings: Settings, client: LLMClient,
                 base_seed: int | None = None) -> PipelineResult:
    """What the app runs, chosen by ``pipeline.mode``."""
    run = run_single if settings.pipeline.mode == "single" else run_pipeline
    return run(poll, settings, client, base_seed)


def run(poll: PollInput, settings: Settings, client: LLMClient, base_seed: int | None = None):
    """Same shape as the baselines' ``run``, for ``eval.run_all --systems single``."""
    result = run_single(poll, settings, client, base_seed)
    return result.report, result.trace
