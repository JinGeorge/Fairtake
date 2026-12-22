"""Pydantic models shared by the pipeline, the baselines and the scorer (spec §5).

Sections:
- Input: a poll as the pipeline receives it.
- LLM outputs: the JSON each LLM call must return.
- Report: the final report.
- Internal: working types passed between pipeline stages.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, model_validator

OTHER = "other"
NOT_ADDRESSED = "not_addressed"
RESERVED_STANCES = frozenset({OTHER, NOT_ADDRESSED})
# Ids a model may confuse with a missing value or the `none` group; never valid stance ids.
FORBIDDEN_STANCE_IDS = frozenset({"null", "none"})

GroupType = Literal["for", "against", "conditional", "alternative"]
GROUP_TYPES: tuple[str, ...] = ("for", "against", "conditional", "alternative")
NO_GROUP = "none"
ResponseGroup = Literal["for", "against", "conditional", "alternative", "none"]
TriageReason = Literal["off_topic", "low_content"]
RedactReason = Literal["abuse", "identifying", "injection"]
Kind = Literal["majority", "narrow_majority", "plurality", "no_clear_majority"]
KIND_ORDER: tuple[str, ...] = ("majority", "narrow_majority", "plurality", "no_clear_majority")
ThemeKind = Literal["majority", "narrow_majority", "plurality", "minority"]
LabelStatus = Literal["agreed", "contested", "ambiguous"]
ReportStatus = Literal["ok", "too_few_responses"]
# stance: support or oppose one proposal; choice: pick between options (no group-level result).
QuestionType = Literal["stance", "choice"]
# Why a stance-level result is not robust: label uncertainty between the two passes
# (including exclusions and group mismatches), or close variants of a stance (v2.4).
UnsettledReason = Literal["labels", "variants"]

RESPONSE_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
STANCE_ID_PATTERN = r"^[a-z0-9_]{1,40}$"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# Input
# ---------------------------------------------------------------------------


class ResponseIn(_Model):
    id: str = Field(pattern=RESPONSE_ID_PATTERN)
    text: str


class PollInput(_Model):
    poll_id: str
    question: str
    sub_questions: list[str] | None = None
    roster_names: list[str] | None = None
    n_invited: int | None = Field(default=None, ge=0)
    n_responses: int | None = None  # present in evalset files; checked, not used
    responses: list[ResponseIn]

    @model_validator(mode="after")
    def _check_responses(self) -> PollInput:
        ids = [r.id for r in self.responses]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate response ids")
        if self.n_responses is not None and self.n_responses != len(self.responses):
            raise ValueError(
                f"n_responses is {self.n_responses} but there are {len(self.responses)} responses"
            )
        return self


# ---------------------------------------------------------------------------
# LLM outputs
# ---------------------------------------------------------------------------


class Stance(_Model):
    id: str = Field(pattern=STANCE_ID_PATTERN)
    label: str
    group: GroupType | None = None
    definition: str
    # The stance this one is a close variant of: the same answer with a detail, condition,
    # timing or degree added (v2.4). Set by Call 1, checked by ``resolve_variants``.
    variant_of: str | None = None


class SubIssue(_Model):
    id: str = Field(pattern=STANCE_ID_PATTERN)
    description: str
    question_type: QuestionType = "stance"


def apply_question_types(sub_issues: list[SubIssue], codebook: dict[str, list[Stance]]) -> dict[str, list[Stance]]:
    """A choice sub-issue has no for/against: every stance in it gets group null (spec §4.2).

    The LLM only says which kind of question it is; code applies what that means.
    """
    choice = {s.id for s in sub_issues if s.question_type == "choice"}
    return {
        sid: [s.model_copy(update={"group": None}) if sid in choice else s for s in stances]
        for sid, stances in codebook.items()
    }


def choice_sub_ids(codebook: dict[str, list[Stance]]) -> set[str]:
    """Sub-issues with no grouped real stance: choice questions, whose labels get group none."""
    return {
        sid for sid, stances in codebook.items()
        if all(s.group is None for s in stances if s.id not in RESERVED_STANCES)
    }


class RedactSpan(_Model):
    span: str = Field(min_length=1)
    reason: RedactReason


def check_codebook(sub_issues: list[SubIssue], codebook: dict[str, list[Stance]]) -> None:
    """Structural rules every codebook must meet (spec §4.2)."""
    sub_ids = [s.id for s in sub_issues]
    if len(sub_ids) != len(set(sub_ids)):
        raise ValueError("duplicate sub-issue ids")
    if set(codebook) != set(sub_ids):
        raise ValueError("codebook keys must match the sub-issue ids")
    for sub_id, stances in codebook.items():
        ids = [s.id for s in stances]
        if len(ids) != len(set(ids)):
            raise ValueError(f"duplicate stance ids in sub-issue {sub_id!r}")
        missing = RESERVED_STANCES - set(ids)
        if missing:
            raise ValueError(f"sub-issue {sub_id!r} is missing {sorted(missing)}")
        for s in stances:
            if s.id in RESERVED_STANCES and s.group is not None:
                raise ValueError(f"reserved stance {s.id!r} must have group null")
        by_id = {s.id: s for s in stances}
        for s in stances:
            if s.variant_of is None:
                continue
            parent = by_id.get(s.variant_of)
            if s.id in RESERVED_STANCES or parent is None or parent.id in RESERVED_STANCES:
                raise ValueError(f"{sub_id}.{s.id}: variant_of must name another real stance")
            if parent.variant_of is not None or parent.id == s.id:
                raise ValueError(f"{sub_id}.{s.id}: variant_of must name a root stance")


class DesignOutput(_Model):
    """Call 1."""

    proposed_exclusions: dict[str, TriageReason] = Field(default_factory=dict)  # a proposal only (v2.3)
    redact_spans: dict[str, list[RedactSpan]] = Field(default_factory=dict)
    sub_issues: list[SubIssue] = Field(min_length=1)
    codebook: dict[str, list[Stance]]
    notes: list[str] = Field(default_factory=list)  # repairs to Call 1's output (dropped variant links)

    @model_validator(mode="after")
    def _check(self) -> DesignOutput:
        check_codebook(self.sub_issues, self.codebook)
        return self


class Label(_Model):
    """One label from a coding pass (Calls 2a, 2b, 1b).

    ``group`` is the group type of this response, judged from its text (v2.3).
    It is optional in the schema so a missing group fails only this label in
    validation, not the whole call.
    """

    id: str
    sub_issue: str
    stance: str
    group: ResponseGroup | None = None
    evidence: str = ""


class CodingOutput(_Model):
    """Calls 2a and 2b: an exclusion vote, or labels, for every response."""

    exclusions: dict[str, TriageReason] = Field(default_factory=dict)
    labels: list[Label] = Field(default_factory=list)


class OtherPassOutput(_Model):
    """Call 1b: new stances per sub-issue, plus labels for the `other` responses."""

    new_stances: dict[str, list[Stance]] = Field(default_factory=dict)
    labels: list[Label]


class CommonGroundIn(_Model):
    point: str
    ids: list[str]


class WriteOutput(_Model):
    """Call 3."""

    summaries: dict[str, dict[str, str]]
    common_ground: dict[str, list[CommonGroundIn]] = Field(default_factory=dict)


class PrivacyFlag(_Model):
    string: str
    reason: str


class PrivacyOutput(_Model):
    """Call 4."""

    flagged: list[PrivacyFlag] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Wire formats: what the pipeline's LLM calls actually return.
#
# Lists only, every field required, so they work with OpenAI strict structured
# output. Each converts to the internal model above. Rules that depend on the
# poll are checked against the validation context (``LLMClient.call_json``
# passes it), so a broken rule triggers the wrapper's one repair attempt.
# Context keys: ``ids`` (response ids sent), ``max_stances``,
# ``n_sub_questions``, ``sub_issues`` ({sub-issue id: existing stance ids}).
# ---------------------------------------------------------------------------


def _ctx(info: ValidationInfo, key: str, default=None):
    return (info.context or {}).get(key, default)


RESERVED_STANCE_DEFS = (
    Stance(id=OTHER, label="Other", group=None, definition="On topic but fits no stance above"),
    Stance(id=NOT_ADDRESSED, label="Not addressed", group=None, definition="States no position on this sub-issue"),
)


class WireExclusion(_Model):
    id: str
    reason: TriageReason


class WireSpan(_Model):
    id: str
    span: str
    reason: RedactReason


class WireStance(_Model):
    id: str = Field(pattern=STANCE_ID_PATTERN)
    label: str
    group: GroupType | None
    definition: str


class WireCodebookEntry(_Model):
    sub_issue: str
    stances: list[WireStance]


class WireDesignStance(WireStance):
    """A Call 1 stance: may name the stance it is a close variant of (v2.4)."""

    variant_of: str | None = None  # strict mode still lists it as required


class WireDesignCodebookEntry(_Model):
    sub_issue: str
    stances: list[WireDesignStance]


def resolve_variants(stances: list[Stance], question_type: QuestionType) -> tuple[list[Stance], list[str]]:
    """Check Call 1's ``variant_of`` links and point each one at its root stance (spec §4.2, v2.4).

    A link is dropped when it names no other real stance in the sub-issue, is part of a
    loop, or (in a ``stance`` sub-issue) links stances of different groups: a
    ``conditional`` stance is a different answer from a ``for`` one, never a variant.
    Chains are followed to their root, so every kept link names a stance with no link.
    Returns the stances and the ids whose link was dropped.
    """
    by_id = {s.id: s for s in stances}
    parent: dict[str, str] = {}
    dropped: list[str] = []
    for s in stances:
        p = s.variant_of
        if p is None:
            continue
        if p == s.id or p not in by_id or (question_type == "stance" and by_id[p].group != s.group):
            dropped.append(s.id)
        else:
            parent[s.id] = p

    def root(sid: str) -> str | None:
        seen = [sid]
        while seen[-1] in parent:
            nxt = parent[seen[-1]]
            if nxt in seen:
                return None  # a loop
            seen.append(nxt)
        return seen[-1]

    roots = {sid: root(sid) for sid in parent}
    dropped += [sid for sid, r in roots.items() if r is None]
    out = [s.model_copy(update={"variant_of": roots.get(s.id)}) if s.variant_of is not None else s
           for s in stances]
    return out, dropped


def wire_stances(entry_stances: list[WireStance], max_stances: int | None, where: str) -> list[Stance]:
    """Real stances only; checks ids and the stance limit.

    Reserved ids are dropped (code adds them), and so are ``null`` / ``none``:
    small models sometimes list the group types as stances, and such a stance
    names no position. Its responses are then labelled with a real stance,
    ``other`` or ``not_addressed`` by the coding passes.
    """
    real = [Stance(**s.model_dump()) for s in entry_stances
            if s.id not in RESERVED_STANCES and s.id not in FORBIDDEN_STANCE_IDS]
    ids = [s.id for s in real]
    if len(ids) != len(set(ids)):
        raise ValueError(f"{where}: duplicate stance ids")
    if max_stances is not None and len(real) > max_stances:
        raise ValueError(f"{where}: {len(real)} stances, at most {max_stances} allowed")
    return real


class DesignWire(_Model):
    """Call 1. ``other`` and ``not_addressed`` are added by code if missing."""

    proposed_exclusions: list[WireExclusion]
    redact_spans: list[WireSpan]
    sub_issues: list[SubIssue]
    codebook: list[WireDesignCodebookEntry]

    @model_validator(mode="after")
    def _check(self, info: ValidationInfo) -> DesignWire:
        self.to_internal(info.context or {})
        return self

    def to_internal(self, context: dict | None = None) -> DesignOutput:
        ctx = context or {}
        if not self.sub_issues:
            raise ValueError("at least one sub-issue is required")
        n_sub = ctx.get("n_sub_questions")
        if n_sub and len(self.sub_issues) != n_sub:
            raise ValueError(f"use exactly the {n_sub} given sub-questions as sub-issues")
        entries: dict[str, WireDesignCodebookEntry] = {}
        for entry in self.codebook:
            if entry.sub_issue in entries:
                raise ValueError(f"codebook lists sub-issue {entry.sub_issue!r} twice")
            entries[entry.sub_issue] = entry
        codebook = {}
        notes: list[str] = []
        for sub in self.sub_issues:
            if sub.id not in entries:
                raise ValueError(f"codebook is missing sub-issue {sub.id!r}")
            real = wire_stances(entries[sub.id].stances, ctx.get("max_stances"), sub.id)
            if not real:
                raise ValueError(f"sub-issue {sub.id!r} needs at least one stance")
            real, dropped = resolve_variants(real, sub.question_type)
            notes += [f"{sub.id}.{sid}.variant_of:dropped" for sid in dropped]
            codebook[sub.id] = real + list(RESERVED_STANCE_DEFS)
        ids = ctx.get("ids")
        proposed: dict[str, str] = {}
        for ex in self.proposed_exclusions:
            if ids is None or ex.id in ids:
                proposed.setdefault(ex.id, ex.reason)
        spans: dict[str, list[RedactSpan]] = {}
        for s in self.redact_spans:
            if (ids is None or s.id in ids) and s.span.strip():
                spans.setdefault(s.id, []).append(RedactSpan(span=s.span, reason=s.reason))
        return DesignOutput(proposed_exclusions=proposed, redact_spans=spans, sub_issues=self.sub_issues,
                            codebook=apply_question_types(self.sub_issues, codebook), notes=notes)


class CodingWire(_Model):
    """Calls 2a, 2b, the validation retries and Call 1b-check."""

    exclusions: list[WireExclusion]
    labels: list[Label]

    def exclusion_votes(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for ex in self.exclusions:
            out.setdefault(ex.id, ex.reason)
        return out


class OtherWire(_Model):
    """Call 1b: new stances for the sub-issues it was asked about, and labels for those responses."""

    new_stances: list[WireCodebookEntry]
    labels: list[Label]

    @model_validator(mode="after")
    def _check(self, info: ValidationInfo) -> OtherWire:
        existing = _ctx(info, "sub_issues")
        for entry in self.new_stances:
            if existing is not None and entry.sub_issue not in existing:
                raise ValueError(f"new_stances names unknown sub-issue {entry.sub_issue!r}")
            new = wire_stances(entry.stances, _ctx(info, "max_stances"), entry.sub_issue)
            if existing is not None and {s.id for s in new} & set(existing[entry.sub_issue]):
                raise ValueError(f"{entry.sub_issue}: a new stance reuses an existing stance id")
        return self

    def stances_by_sub(self) -> dict[str, list[Stance]]:
        out: dict[str, list[Stance]] = {}
        for entry in self.new_stances:
            out.setdefault(entry.sub_issue, []).extend(wire_stances(entry.stances, None, entry.sub_issue))
        return out


class WireSummary(_Model):
    sub_issue: str
    stance: str
    summary: str


class WireCommonGround(_Model):
    sub_issue: str
    point: str
    ids: list[str]


class WriteWire(_Model):
    """Call 3."""

    summaries: list[WireSummary]
    common_ground: list[WireCommonGround]

    def to_internal(self) -> WriteOutput:
        summaries: dict[str, dict[str, str]] = {}
        for s in self.summaries:
            summaries.setdefault(s.sub_issue, {}).setdefault(s.stance, s.summary)
        common: dict[str, list[CommonGroundIn]] = {}
        for c in self.common_ground:
            common.setdefault(c.sub_issue, []).append(CommonGroundIn(point=c.point, ids=c.ids))
        return WriteOutput(summaries=summaries, common_ground=common)


# ---------------------------------------------------------------------------
# Baseline LLM outputs (spec §7). Lists only, no maps, so they work with
# OpenAI strict structured output; every field is required.
# ---------------------------------------------------------------------------


class BaselineExclusion(_Model):
    id: str
    reason: TriageReason


class BaselineTheme(_Model):
    id: str
    label: str
    group: GroupType | None
    definition: str
    summary: str
    response_ids: list[str]


class BaselineSubIssue(_Model):
    id: str
    description: str
    question_type: QuestionType = "stance"
    themes: list[BaselineTheme]
    not_addressed_ids: list[str]


class StrongBaselineOutput(_Model):
    """Strong baseline: every response in a theme or excluded; code counts."""

    exclusions: list[BaselineExclusion]
    sub_issues: list[BaselineSubIssue] = Field(min_length=1)

    @model_validator(mode="after")
    def _one_sub_issue_per_sub_question(self, info: ValidationInfo) -> StrongBaselineOutput:
        n = _ctx(info, "n_sub_questions")
        if n and len(self.sub_issues) != n:
            raise ValueError(f"expected {n} sub-issues, one per sub-question in order, got {len(self.sub_issues)}")
        return self


class NaiveTheme(BaselineTheme):
    count: int


class NaiveSubIssue(_Model):
    id: str
    description: str
    themes: list[NaiveTheme]
    not_addressed_ids: list[str]
    result_kind: Kind
    leading_theme: str | None
    group_kind: Kind | None
    leading_group: Literal["for", "against"] | None


class NaiveBaselineOutput(_Model):
    """Naive baseline: the model also writes the counts and the majority calls."""

    n_respondents: int
    exclusions: list[BaselineExclusion]
    sub_issues: list[NaiveSubIssue] = Field(min_length=1)


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


class Excluded(_Model):
    no_content: int = 0
    off_topic: int = 0
    low_content: int = 0
    no_position: int = 0

    @property
    def total(self) -> int:
        return self.no_content + self.off_topic + self.low_content + self.no_position


class StanceResult(_Model):
    kind: Kind
    stance_id: str | None = None
    robust: bool | None = None
    alt_kinds: list[Kind] | None = None
    unsettled_by: list[UnsettledReason] | None = None  # set when robust is false (v2.4)


class GroupResult(BaseModel):
    model_config = ConfigDict(
        extra="forbid", validate_by_name=True, validate_by_alias=True, serialize_by_alias=True
    )

    kind: Kind
    group: GroupType | None = None
    robust: bool | None = None
    alt_kinds: list[Kind] | None = None
    for_: int = Field(alias="for", ge=0)
    against: int = Field(ge=0)
    conditional: int = Field(ge=0)
    alternative: int = Field(ge=0)


class Theme(_Model):
    stance_id: str
    label: str
    group: GroupType | None = None
    summary: str
    count: int = Field(ge=0)
    of_total: int = Field(ge=0)
    of_addressed: int = Field(ge=0)
    x_of_y: str
    kind: ThemeKind
    contested: int | None = None
    group_mismatch: int | None = None  # members whose own group differs from this stance's group
    variant_of: str | None = None  # the stance this one is a close variant of (v2.4)
    response_ids: list[str] = Field(default_factory=list)


class CommonGround(_Model):
    point: str
    response_ids: list[str] = Field(default_factory=list)  # stripped when the app stores a report
    # Filled in by the app before ``response_ids`` are stripped (app spec §7.4, §8.4 item 4),
    # so the report page can say who shares the point. The pipeline leaves them unset.
    n_respondents: int | None = Field(default=None, ge=0)
    groups: list[GroupType] | None = None  # group types of the respondents' stances, in GROUP_TYPES order
    stance_ids: list[str] | None = None  # the respondents' stances, in report order


class SubIssueReport(_Model):
    id: str
    description: str
    question_type: QuestionType = "stance"
    not_addressed: int = Field(ge=0)
    addressed: int = Field(ge=0)
    other_count: int = Field(ge=0)
    contested_count: int | None = None
    group_flags: list[str] = Field(default_factory=list)  # stance ids whose group type looks wrong
    stance_result: StanceResult
    group_result: GroupResult | None = None
    themes: list[Theme]
    common_ground: list[CommonGround] = Field(default_factory=list)
    # Internal, for evaluation and audit; stripped from the public view.
    other_ids: list[str] = Field(default_factory=list)
    not_addressed_ids: list[str] = Field(default_factory=list)
    contested_ids: list[str] = Field(default_factory=list)
    response_groups: dict[str, ResponseGroup] = Field(default_factory=dict)


class Meta(_Model):
    run_index: int = 1
    mode: Literal["single", "full"] | None = None  # how the poll was analysed; None: before modes, or a baseline
    llm_calls: int = 0
    models: dict[str, str] = Field(default_factory=dict)
    base_seed: int | None = None
    cost_usd: float | None = None
    latency_s: float | None = None
    pass_agreement: float | None = None
    group_agreement: float | None = None
    exclusion_agreement: float | None = None
    call1_exclusion_agreement: float | None = None
    other_rate_before: float | None = None
    other_rate_after: float | None = None
    redactions: dict[str, int] = Field(default_factory=dict)
    excluded_ids: dict[str, list[str]] = Field(default_factory=dict)
    withheld_from_summary: list[str] = Field(default_factory=list)
    leak_replacements: list[str] = Field(default_factory=list)
    privacy_replacements: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)  # repairs made to LLM output, by id or location only


class Report(_Model):
    poll_id: str
    question: str | None = None  # the poll's question, shown on the report page (app spec §8.4 item 1)
    status: ReportStatus
    n_invited: int | None = None
    n_received: int = Field(ge=0)
    n_respondents: int = Field(ge=0)
    excluded: Excluded
    contested_exclusions: int | None = None
    ambiguous_count: int = Field(default=0, ge=0)
    sub_issues: list[SubIssueReport] = Field(default_factory=list)
    overall_summary: str
    meta: Meta = Field(default_factory=Meta)


# ---------------------------------------------------------------------------
# Internal
# ---------------------------------------------------------------------------


class FinalLabel(_Model):
    """A reconciled label for one response on one sub-issue (spec §4.5).

    ``group`` is the response's own group; ``None`` means it was not labelled
    per response (the baselines) and the stance's group is used instead.
    """

    stance: str
    status: LabelStatus
    alt: str | None = None
    group: ResponseGroup | None = None
    group_status: LabelStatus | None = None
    alt_group: ResponseGroup | None = None


class FinalExclusion(_Model):
    """A reconciled exclusion for one response (spec §4.5, v2.3).

    ``alt`` holds pass B's labels when pass B labelled the response instead.
    """

    reason: TriageReason
    status: Literal["agreed", "contested"]
    alt: dict[str, FinalLabel] | None = None
