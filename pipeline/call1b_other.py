"""Call 1b: second pass on `other` (spec §4.6).

Runs when a sub-issue has at least ``other_recode_min`` responses labelled
`other`, at most once per poll, as two calls:

- propose (Call 1b): new stances plus labels for those responses; these count
  as pass A;
- check (Call 1b-check): the Call 2 prompt re-codes the same ids against the
  extended codebook; these count as pass B. No further retry.

The orchestrator reconciles the two and replaces only those labels.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pipeline.call2_code import code_once
from pipeline.config import Settings
from pipeline.llm import LLMClient, Usage
from pipeline.prompting import codebook_text, load_prompt, question_text, responses_block
from pipeline.validate import validate_pass
from schema.report import RESERVED_STANCES, Label, OtherWire, Stance, SubIssue, choice_sub_ids

CALL = "call1b_other"
CHECK_CALL = "call2b_code"


@dataclass
class OtherPass:
    codebook: dict[str, list[Stance]]  # the full codebook, extended
    new_stances: dict[str, list[str]]  # sub-issue -> ids of the stances added
    pass_a: dict[str, dict[str, Label]]  # valid labels from the propose call, only (id, sub) that were other
    pass_b: dict[str, dict[str, Label]] | None  # valid labels from the check call


def _extend(codebook: Mapping[str, Sequence[Stance]], new: Mapping[str, Sequence[Stance]]) -> dict[str, list[Stance]]:
    out = {}
    choice = choice_sub_ids(dict(codebook))
    for sub, stances in codebook.items():
        real = [s for s in stances if s.id not in RESERVED_STANCES]
        reserved = [s for s in stances if s.id in RESERVED_STANCES]
        added = list(new.get(sub, []))
        if sub in choice:
            added = [s.model_copy(update={"group": None}) for s in added]
        out[sub] = real + added + reserved
    return out


def _valid(labels: Sequence[Label], others: Mapping[str, Sequence[str]], codebook: Mapping[str, Sequence[Stance]],
           texts: Mapping[str, str]) -> dict[str, dict[str, Label]]:
    out: dict[str, dict[str, Label]] = {}
    for sub, ids in others.items():
        mine = [lab for lab in labels if lab.sub_issue == sub and lab.id in set(ids)]
        result = validate_pass(mine, list(ids), {sub: codebook[sub]}, texts)
        for rid, per_sub in result.labels.items():
            out.setdefault(rid, {})[sub] = per_sub[sub]
    return out


def run(client: LLMClient, usage: Usage, settings: Settings, *, question: str, sub_issues: Sequence[SubIssue],
        codebook: Mapping[str, Sequence[Stance]], others: Mapping[str, Sequence[str]], texts: Mapping[str, str],
        seed_a: int, seed_b: int, double_coding: bool) -> OtherPass:
    """``others``: sub-issue -> ids labelled `other` there (only sub-issues that trigger)."""
    subs = [s for s in sub_issues if s.id in others]
    ids = sorted({rid for group in others.values() for rid in group})
    listing = "\n".join(f"- `{sub}`: {', '.join(others[sub])}" for sub in others)
    user = "\n\n".join([
        question_text(question),
        "Existing coding scheme:\n" + codebook_text(subs, codebook),
        "Responses labelled `other`, by sub-issue:\n" + listing,
        responses_block(ids, texts),
    ])
    context = {"sub_issues": {sub: [s.id for s in codebook[sub]] for sub in others},
               "max_stances": settings.pipeline.max_stances}
    wire = client.call_json(CALL, load_prompt(CALL), user, OtherWire, usage, seed=seed_a, context=context)
    new = {sub: stances for sub, stances in wire.stances_by_sub().items() if sub in others}
    extended = _extend(codebook, new)
    pass_a = _valid(wire.labels, others, extended, texts)

    pass_b = None
    if double_coding:
        restricted = {sub: extended[sub] for sub in others}
        labels_b, _ = code_once(client, usage, CHECK_CALL, question=question, sub_issues=subs,
                                codebook=restricted, ids=ids, texts=texts, seed=seed_b)
        pass_b = _valid(labels_b, others, extended, texts)
    return OtherPass(extended, {sub: [s.id for s in st] for sub, st in new.items()}, pass_a, pass_b)
