"""Pydantic models shared by the pipeline, the baselines and the scorer (spec §5).

Sections:
- Input: a poll as the pipeline receives it.
- LLM outputs: the JSON each LLM call must return.
- Report: the final report. Some fields were only ever set by the two-pass pipeline, which has been
  removed; they stay because stored reports hold them, and are marked "two-pass".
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
Kind = Literal["majority", "narrow_majority", "plurality", "no_clear_majority"]
ThemeKind = Literal["majority", "narrow_majority", "plurality", "minority"]
ReportStatus = Literal["ok", "too_few_responses"]
# stance: support or oppose one proposal; choice: pick between options (no group-level result).
QuestionType = Literal["stance", "choice"]
# Why a stance-level result is not robust: label uncertainty between the two passes
# (including exclusions and group mismatches), or close variants of a stance (v2.4). Two-pass.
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


class SubIssue(_Model):
    id: str = Field(pattern=STANCE_ID_PATTERN)
    description: str
    question_type: QuestionType = "stance"


class CommonGroundIn(_Model):
    point: str
    ids: list[str]


class WriteOutput(_Model):
    """Call 3."""

    summaries: dict[str, dict[str, str]]
    common_ground: dict[str, list[CommonGroundIn]] = Field(default_factory=dict)


class FoundNames(_Model):
    """The names call: people named in the responses, as written there."""

    names: list[str] = Field(default_factory=list)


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
# Context key: ``n_sub_questions``.
# ---------------------------------------------------------------------------


def _ctx(info: ValidationInfo, key: str, default=None):
    return (info.context or {}).get(key, default)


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


class RewrittenText(_Model):
    id: str
    text: str


class RewriteWire(_Model):
    """The rewrite of leaking texts (spec §25)."""

    texts: list[RewrittenText]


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
    robust: bool | None = None  # two-pass, like the next two; null when each response was read once
    alt_kinds: list[Kind] | None = None
    unsettled_by: list[UnsettledReason] | None = None  # set when robust is false (v2.4)


class GroupResult(BaseModel):
    model_config = ConfigDict(
        extra="forbid", validate_by_name=True, validate_by_alias=True, serialize_by_alias=True
    )

    kind: Kind
    group: GroupType | None = None
    robust: bool | None = None  # two-pass
    alt_kinds: list[Kind] | None = None  # two-pass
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
    contested: int | None = None  # two-pass
    group_mismatch: int | None = None  # two-pass: members whose own group differs from this stance's group
    variant_of: str | None = None  # two-pass: the stance this one is a close variant of (v2.4)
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
    contested_count: int | None = None  # two-pass
    group_flags: list[str] = Field(default_factory=list)  # two-pass: stance ids whose group type looks wrong
    stance_result: StanceResult
    group_result: GroupResult | None = None
    themes: list[Theme]
    common_ground: list[CommonGround] = Field(default_factory=list)
    # Internal, for evaluation and audit; stripped from the public view.
    other_ids: list[str] = Field(default_factory=list)
    not_addressed_ids: list[str] = Field(default_factory=list)
    contested_ids: list[str] = Field(default_factory=list)  # two-pass
    response_groups: dict[str, ResponseGroup] = Field(default_factory=dict)


class Meta(_Model):
    run_index: int = 1
    mode: Literal["single", "full"] | None = None  # full: the two-pass pipeline; None: before modes, or a baseline
    llm_calls: int = 0
    models: dict[str, str] = Field(default_factory=dict)
    base_seed: int | None = None
    cost_usd: float | None = None
    latency_s: float | None = None
    # Two-pass, down to other_rate_after; so is withheld_from_summary.
    pass_agreement: float | None = None
    group_agreement: float | None = None
    exclusion_agreement: float | None = None
    call1_exclusion_agreement: float | None = None
    other_rate_before: float | None = None
    other_rate_after: float | None = None
    redactions: dict[str, int] = Field(default_factory=dict)  # counts only; now just `names`, older reports have more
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
    contested_exclusions: int | None = None  # two-pass
    ambiguous_count: int = Field(default=0, ge=0)  # two-pass
    sub_issues: list[SubIssueReport] = Field(default_factory=list)
    overall_summary: str
    meta: Meta = Field(default_factory=Meta)
