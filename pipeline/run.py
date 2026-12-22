"""The full pipeline end to end (spec §3), the app's ``full`` mode: ``run_pipeline(poll, settings, client, base_seed)``.

Prepare → Call 1 → Calls 2a/2b (validate, retry) → Reconcile → Call 1b (if any
`other`) → Count → Call 3 (one regeneration on leaks) → Finalize → Call 4 →
Finalize again with the flagged strings.

Every ablation flag from §8.5 is honoured (``shuffle``, ``double_coding``,
``validation_retry``, ``other_second_pass``, ``privacy_review``); per-call
models come from ``llm.models``. The call budget is 10 on a poll that fits in
one coding batch, plus one call per pass for each extra batch; going over it
raises ``LLMError`` instead of carrying on.

The returned trace holds each stage's parsed output, including evidence
quotes. It is for error analysis on synthetic eval data only and must never be
persisted for real polls (spec §4.1).
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import Any

from pipeline import call1_design, call1b_other, call2_code, call3_write, call4_privacy
from pipeline.config import Settings
from pipeline.count import count_poll
from pipeline.finalize import LeakChecker, find_leaks, finalize, too_few_report, user_visible_strings
from pipeline.llm import LLMClient, LLMError, Usage
from pipeline.prepare import prepare
from pipeline.reconcile import exclusion_agreement_with, mark_contested, reconcile, reconcile_label
from pipeline.seeds import base_seed_for, call_seeds, shuffled
from pipeline.validate import apply_redactions, redaction_counts, validate_spans
from schema.report import OTHER, Excluded, FinalLabel, Meta, PollInput, Report

BASE_CALL_BUDGET = 10


@dataclass
class PipelineResult:
    report: Report
    trace: dict[str, Any] = field(default_factory=dict)


def call_budget(n_coded: int, coding_batch: int) -> int:
    extra_batches = max(math.ceil(n_coded / coding_batch) - 1, 0)
    return BASE_CALL_BUDGET + 2 * extra_batches


def _check_budget(usage: Usage, budget: int, stage: str) -> None:
    if usage.n_calls > budget:
        raise LLMError(f"call budget exceeded after {stage}: {usage.n_calls} calls, limit {budget}")


def _share(labels: Mapping[str, Mapping[str, FinalLabel]], test) -> float | None:
    values = [test(lab) for per_sub in labels.values() for lab in per_sub.values()]
    return sum(values) / len(values) if values else None


def _dump(obj: Any) -> Any:
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    if isinstance(obj, dict):
        return {k: _dump(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_dump(v) for v in obj]
    return obj


def write_and_review(client: LLMClient, usage: Usage, trace: dict[str, Any], final_args: Mapping[str, Any], *,
                     texts: Mapping[str, str], withheld: Collection[str], seed: int) -> Report:
    """Calls 3 and 4 on counted responses, and the finished report. Both modes end here."""
    count, p = final_args["count"], final_args["settings"]
    if count.status != "ok":
        report = finalize(written=None, **final_args)
    else:
        # Call 3: Write, with one regeneration if anything leaks
        write_args = dict(question=final_args["question"], sub_issues=final_args["sub_issues"],
                          codebook=final_args["codebook"], count=count, texts=texts, withheld=withheld, seed=seed + 5)
        written = call3_write.run(client, usage, **write_args)
        checker = LeakChecker(final_args["response_texts"], final_args["question"], final_args["roster_names"],
                              p.leak_ngram)
        leaks = find_leaks(written, checker)
        if leaks:
            trace["write_first"] = _dump(written)
            written = call3_write.run(client, usage, offending=leaks, **write_args)
        trace["write"] = _dump(written)
        report = finalize(written=written, **final_args)

        # Call 4: privacy review of the report text only
        if p.privacy_review:
            flagged = call4_privacy.run(client, usage, strings=user_visible_strings(report), seed=seed + 6)
            trace["privacy_flagged"] = flagged
            if flagged:
                report = finalize(written=written, privacy_flagged=flagged, **final_args)

    report.meta.llm_calls = usage.n_calls
    report.meta.models = usage.models
    report.meta.cost_usd = usage.cost_usd
    report.meta.latency_s = usage.latency_s
    trace["calls"] = [c.__dict__ for c in usage.calls]
    return report


def run_pipeline(poll: PollInput, settings: Settings, client: LLMClient,
                 base_seed: int | None = None) -> PipelineResult:
    p = settings.pipeline
    seed = base_seed if base_seed is not None else base_seed_for(poll.poll_id)
    seeds = call_seeds(seed)
    usage = Usage()
    trace: dict[str, Any] = {}

    prepared = prepare(poll, p, settings.scrub)
    if prepared.status != "ok":
        report = too_few_report(poll.poll_id, prepared.n_received, prepared.n_received, Excluded(),
                                poll.n_invited, Meta(base_seed=seed), question=poll.question)
        return PipelineResult(report, trace)
    kept = prepared.kept_ids
    budget = call_budget(len(kept), p.coding_batch)

    # Call 1: Design
    order = shuffled(kept, seeds["call1"]) if p.shuffle else list(kept)
    design = call1_design.run(client, usage, settings, question=poll.question, sub_questions=poll.sub_questions,
                              order=order, texts=prepared.scrubbed, seed=seeds["call1"])
    trace["design"] = _dump(design)
    spans_check = validate_spans(design.redact_spans, prepared.scrubbed)
    spans = spans_check.spans
    coding_texts = {rid: apply_redactions(prepared.scrubbed[rid], spans.get(rid, []), {"injection"}) for rid in kept}
    sub_issues, codebook = design.sub_issues, design.codebook
    sub_ids = [s.id for s in sub_issues]

    # Calls 2a / 2b
    common = dict(question=poll.question, sub_issues=sub_issues, codebook=codebook, ids=kept, texts=coding_texts)
    pass_a = call2_code.run_pass(client, usage, settings, "call2a_code", seed=seeds["pass_a"], **common)
    pass_b = (call2_code.run_pass(client, usage, settings, "call2b_code", seed=seeds["pass_b"], **common)
              if p.double_coding else None)
    _check_budget(usage, budget, "coding")
    trace["pass_a"] = _dump({"labels": pass_a.labels, "excluded": pass_a.excluded, "failed": pass_a.failed_ids})
    if pass_b is not None:
        trace["pass_b"] = _dump({"labels": pass_b.labels, "excluded": pass_b.excluded, "failed": pass_b.failed_ids})

    rec = reconcile(kept, sub_ids, pass_a.labels, pass_b.labels if pass_b else None,
                    pass_a.excluded, pass_b.excluded if pass_b else None)
    is_other = lambda lab: lab.stance == OTHER  # noqa: E731
    other_before = _share(rec.labels, is_other)

    # Call 1b: second pass on `other`
    others = {
        sub: [rid for rid in rec.labels if rec.labels[rid][sub].stance == OTHER]
        for sub in sub_ids
    }
    others = {sub: ids for sub, ids in others.items() if len(ids) >= p.other_recode_min}
    if p.other_second_pass and others:
        op = call1b_other.run(client, usage, settings, question=poll.question, sub_issues=sub_issues,
                              codebook=codebook, others=others, texts=coding_texts,
                              seed_a=seed + 3, seed_b=seed + 4, double_coding=p.double_coding)
        codebook = op.codebook
        for sub, ids in others.items():
            for rid in ids:
                a = op.pass_a.get(rid, {}).get(sub)
                b = op.pass_b.get(rid, {}).get(sub) if op.pass_b is not None else None
                if a is None and b is None:
                    continue  # stays `other`
                final = reconcile_label(a, b, p.double_coding)
                rec.labels[rid][sub] = mark_contested(final) if rid in rec.alt_exclusions else final
        trace["other_pass"] = _dump({"new_stances": op.new_stances, "pass_a": op.pass_a, "pass_b": op.pass_b})
        _check_budget(usage, budget, "Call 1b")
    other_after = _share(rec.labels, is_other)

    # Count
    count = count_poll(
        n_received=prepared.n_received, no_content_ids=prepared.no_content_ids, kept_ids=kept,
        codebook=codebook, labels=rec.labels, settings=p, exclusions=rec.exclusions,
        alt_exclusions=rec.alt_exclusions, double_coded=p.double_coding,
    )

    two = p.double_coding
    meta = Meta(
        mode="full",
        base_seed=seed,
        pass_agreement=_share(rec.labels, lambda lab: lab.status == "agreed") if two else None,
        group_agreement=_share(rec.labels, lambda lab: lab.group_status == "agreed") if two else None,
        exclusion_agreement=rec.exclusion_agreement,
        call1_exclusion_agreement=exclusion_agreement_with(design.proposed_exclusions, rec.exclusions, kept),
        other_rate_before=other_before,
        other_rate_after=other_after,
        redactions=redaction_counts(spans),
        withheld_from_summary=list(spans_check.withheld),
        notes=list(design.notes),
    )
    final_args = dict(
        poll_id=poll.poll_id, question=poll.question, count=count, sub_issues=sub_issues, codebook=codebook,
        response_texts=list(prepared.raw.values()) + list(prepared.scrubbed.values()),
        roster_names=prepared.roster_names, n_invited=poll.n_invited, settings=p, meta=meta,
    )

    redacted = {rid: apply_redactions(prepared.scrubbed[rid], spans.get(rid, [])) for rid in kept}
    report = write_and_review(client, usage, trace, final_args, texts=redacted,
                              withheld=set(spans_check.withheld), seed=seed)
    _check_budget(usage, budget, "Call 4")
    return PipelineResult(report, trace)


def run(poll: PollInput, settings: Settings, client: LLMClient, base_seed: int | None = None):
    """Same shape as the baselines' ``run``: (report, extra output to save)."""
    result = run_pipeline(poll, settings, client, base_seed)
    return result.report, result.trace
