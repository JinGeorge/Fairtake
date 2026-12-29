"""Group every response with one LLM call, then count in code (spec §7, §16).

The first LLM call of the app's analysis and the whole of the strong baseline,
so the app runs exactly what the unseen-poll test measured. The naive baseline
shares the helpers. The input is scrubbed, escaped, wrapped and in seeded
shuffled order.

LLM output is repaired in code where it breaks the "every response exactly
once" rule; each repair is recorded in ``meta.notes`` by response id or
location only, never by content.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from pipeline.config import Settings
from pipeline.count import CountResult, count_poll
from pipeline.llm import LLMClient, Usage
from pipeline.prepare import PreparedPoll
from pipeline.prompting import load_prompt
from pipeline.seeds import shuffled
from schema.report import (
    NOT_ADDRESSED,
    OTHER,
    FORBIDDEN_STANCE_IDS,
    RESERVED_STANCES,
    BaselineExclusion,
    BaselineSubIssue,
    BaselineTheme,
    Meta,
    PollInput,
    Stance,
    StrongBaselineOutput,
    SubIssue,
    TriageReason,
)

CALL = "single_group"
_ID_CHARS = re.compile(r"[^a-z0-9_]+")
_MAX_ID = 40


def user_message(prepared: PreparedPoll, sub_questions: Sequence[str] | None, seed: int, shuffle: bool) -> str:
    ids = shuffled(prepared.kept_ids, seed) if shuffle else list(prepared.kept_ids)
    lines = [f"Question: {prepared.question}"]
    if sub_questions:
        lines.append("Sub-questions:")
        lines += [f"{i + 1}. {q}" for i, q in enumerate(sub_questions)]
    lines += ["", f"Responses ({len(ids)}):"]
    lines += [prepared.wrapped[rid] for rid in ids]
    return "\n".join(lines)


def clean_id(raw: str, used: set[str], fallback: str) -> str:
    """A valid, unique stance or sub-issue id (``^[a-z0-9_]{1,40}$``, not reserved)."""
    out = _ID_CHARS.sub("_", raw.strip().lower()).strip("_")[:_MAX_ID]
    if not out or out in used or out in RESERVED_STANCES or out in FORBIDDEN_STANCE_IDS:
        out = fallback
        k = 2
        while out in used:
            out = f"{fallback}_{k}"
            k += 1
    used.add(out)
    return out


@dataclass
class Placement:
    """Where each kept response landed, after repairs."""

    exclusions: dict[str, TriageReason]
    sub_issues: list[SubIssue]
    theme_ids: dict[str, list[str]]  # sub-issue id -> clean theme ids, in model order
    raw_theme_ids: dict[str, dict[str, str]]  # sub-issue id -> model theme id -> clean id
    placed: dict[str, dict[str, str]]  # sub-issue id -> response id -> theme id / other / not_addressed
    notes: list[str] = field(default_factory=list)


def place(prepared: PreparedPoll, exclusions_out: Sequence[BaselineExclusion],
          subs_out: Sequence[BaselineSubIssue]) -> Placement:
    kept = set(prepared.kept_ids)
    notes: list[str] = []

    exclusions: dict[str, TriageReason] = {}
    for ex in exclusions_out:
        if ex.id not in kept:
            notes.append(f"exclusions: unknown id {ex.id}")
        elif ex.id in exclusions:
            notes.append(f"exclusions: duplicate id {ex.id}")
        else:
            exclusions[ex.id] = ex.reason
    coded = [rid for rid in prepared.kept_ids if rid not in exclusions]

    used_subs: set[str] = set()
    sub_issues, theme_ids, raw_ids, placed = [], {}, {}, {}
    for i, sub in enumerate(subs_out):
        sid = clean_id(sub.id, used_subs, "main" if i == 0 else f"sub{i + 1}")
        sub_issues.append(SubIssue(id=sid, description=sub.description,
                                   question_type=getattr(sub, "question_type", "stance")))
        used_themes: set[str] = set()
        raw_ids[sid] = {}
        theme_ids[sid] = []
        where: dict[str, str] = {}
        groups = [(t.id, t.response_ids) for t in sub.themes] + [(NOT_ADDRESSED, sub.not_addressed_ids)]
        for j, (raw, ids) in enumerate(groups):
            if j == len(sub.themes):  # the last group is not_addressed_ids
                tid = NOT_ADDRESSED
            else:
                tid = clean_id(raw, used_themes, f"theme{j + 1}")
                raw_ids[sid].setdefault(raw, tid)
                theme_ids[sid].append(tid)
            for rid in ids:
                if rid not in kept:
                    notes.append(f"{sid}: unknown id {rid}")
                elif rid in exclusions:
                    notes.append(f"{sid}: excluded id {rid} also placed")
                elif rid in where:
                    notes.append(f"{sid}: duplicate id {rid}")
                else:
                    where[rid] = tid
        for rid in coded:
            if rid not in where:
                notes.append(f"{sid}: missing id {rid} counted as other")
                where[rid] = OTHER
        placed[sid] = where
    return Placement(exclusions, sub_issues, theme_ids, raw_ids, placed, notes)


def codebook_for(subs_out: Sequence[BaselineSubIssue], placement: Placement) -> dict[str, list[Stance]]:
    codebook = {}
    for sub, meta in zip(subs_out, placement.sub_issues):
        choice = meta.question_type == "choice"
        stances = [
            Stance(id=tid, label=t.label, group=None if choice else t.group, definition=t.definition)
            for t, tid in zip(sub.themes, placement.theme_ids[meta.id])
        ]
        stances += [
            Stance(id=OTHER, label="Other", group=None, definition="On topic but fits no stance above"),
            Stance(id=NOT_ADDRESSED, label="Not addressed", group=None, definition="States no position"),
        ]
        codebook[meta.id] = stances
    return codebook


def summaries_for(subs_out: Sequence[BaselineSubIssue], placement: Placement) -> dict[str, dict[str, str]]:
    return {
        meta.id: {tid: t.summary for t, tid in zip(sub.themes, placement.theme_ids[meta.id])}
        for sub, meta in zip(subs_out, placement.sub_issues)
    }


def run_meta(usage: Usage, base_seed: int, notes: Sequence[str] = ()) -> Meta:
    return Meta(
        llm_calls=usage.n_calls,
        models=usage.models,
        base_seed=base_seed,
        cost_usd=usage.cost_usd,
        latency_s=usage.latency_s,
        notes=list(notes),
    )


def response_texts(prepared: PreparedPoll) -> list[str]:
    """Raw and scrubbed texts, for the leakage check."""
    return list(prepared.raw.values()) + list(prepared.scrubbed.values())


def system_prompt(settings: Settings) -> str:
    return load_prompt(CALL, max_stances=settings.pipeline.max_stances,
                       extra_rules="- Do not count responses or say which view is the majority; only group them.")


@dataclass
class Grouped:
    output: StrongBaselineOutput
    placement: Placement
    codebook: dict[str, list[Stance]]
    count: CountResult


def group_and_count(poll: PollInput, prepared: PreparedPoll, settings: Settings, client: LLMClient, usage: Usage,
                    seed: int) -> Grouped:
    """The one grouping call, its repairs, and the counts and majority calls. Read once, so ``robust`` is null."""
    user = user_message(prepared, poll.sub_questions, seed, settings.pipeline.shuffle)
    context = {"n_sub_questions": len(poll.sub_questions) if poll.sub_questions else None}
    out = client.call_json(CALL, system_prompt(settings), user, StrongBaselineOutput, usage, seed=seed, context=context)
    return count_groups(prepared, out, settings)


def without_names_in_ids(out: StrongBaselineOutput, names_someone: Callable[[str], bool]) -> StrongBaselineOutput:
    """Blank every id built from a person's name; ``clean_id`` then gives it a neutral one."""
    def blank(raw: str) -> str:
        return "" if names_someone(raw) else raw

    return out.model_copy(update={"sub_issues": [
        sub.model_copy(update={"id": blank(sub.id), "themes": [
            t.model_copy(update={"id": blank(t.id)}) for t in sub.themes]})
        for sub in out.sub_issues]})


def count_groups(prepared: PreparedPoll, out: StrongBaselineOutput, settings: Settings) -> Grouped:
    """The repairs, counts and majority calls for one grouping answer. No LLM."""
    placement = place(prepared, out.exclusions, out.sub_issues)
    codebook = codebook_for(out.sub_issues, placement)
    coded = [rid for rid in prepared.kept_ids if rid not in placement.exclusions]
    labels = {rid: {sid: placement.placed[sid][rid] for sid in codebook} for rid in coded}
    count = count_poll(
        n_received=prepared.n_received,
        no_content_ids=prepared.no_content_ids,
        kept_ids=prepared.kept_ids,
        exclusions=placement.exclusions,
        codebook=codebook,
        labels=labels,
        settings=settings.pipeline,
    )
    return Grouped(out, placement, codebook, count)


def combine_single_conditions(g: Grouped, min_group: int, leaks: Callable[[str], bool]) -> StrongBaselineOutput:
    """The grouping answer with one-person conditional views combined into one view (spec §19).

    Only where a sub-issue has at least ``min_group`` of them, so the combined view
    always gets a written summary. Its definition names each condition, for the
    writing call and in case that summary can't be used; a label that ``leaks`` is left out.
    """
    subs = []
    for sub, count in zip(g.output.sub_issues, g.count.sub_issues):
        conditional = [(t, count.stance_members[tid]) for t, tid in zip(sub.themes, g.placement.theme_ids[count.id])
                       if t.group == "conditional" and sub.question_type != "choice"]
        single = [t for t, members in conditional if len(members) == 1]
        if len(single) < max(2, min_group):
            subs.append(sub)
            continue
        ids = [rid for t, members in conditional if len(members) == 1 for rid in members]
        has_larger = any(len(members) > 1 for _, members in conditional)
        named = "; ".join(dict.fromkeys(t.label for t in single if not leaks(t.label)))
        combined = BaselineTheme(
            id="other_conditions" if has_larger else "conditional",
            label="Support with other conditions" if has_larger else "Support with conditions",
            group="conditional",
            definition="Supports the proposal only with a condition" + (f": {named}." if named else "."),
            summary="",  # Call 3 writes it
            response_ids=ids,
        )
        alone = {id(t) for t in single}
        # A response the model listed twice stays where the repair in ``place`` put it.
        others = [t.model_copy(update={"response_ids": [rid for rid in t.response_ids if rid not in ids]})
                  for t in sub.themes if id(t) not in alone]
        themes = [*others, combined]
        subs.append(sub.model_copy(update={"themes": themes}))
    return g.output.model_copy(update={"sub_issues": subs})
