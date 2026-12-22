"""Count stage (spec §4.7): exclusions, counts and majority rules.

Pure functions, no LLM. Shares are compared as exact fractions, so a count that
sits exactly on a threshold (24 of 40 = 0.60) is never misjudged by float error.

Each response is read once, so nothing here says how settled a result is:
``robust`` stays null.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction

from pipeline.config import PipelineSettings
from schema.report import (
    GROUP_TYPES,
    NO_GROUP,
    NOT_ADDRESSED,
    OTHER,
    RESERVED_STANCES,
    Excluded,
    GroupResult,
    Kind,
    Stance,
    StanceResult,
    ThemeKind,
    TriageReason,
)

HALF = Fraction(1, 2)
LEADING_KINDS = frozenset({"majority", "narrow_majority", "plurality"})
TRIAGE_REASONS = ("off_topic", "low_content")


@dataclass(frozen=True)
class SubIssueCount:
    id: str
    stance_counts: dict[str, int]  # every codebook stance, including other / not_addressed
    stance_members: dict[str, list[str]]
    group_totals: dict[str, int]  # for / against / conditional / alternative, from each view's group type
    not_addressed: int
    addressed: int
    other_count: int
    stance_result: StanceResult
    group_result: GroupResult | None
    theme_kinds: dict[str, ThemeKind]  # real stances only
    response_groups: dict[str, str]  # respondent id -> its view's group (none when it has none)


@dataclass(frozen=True)
class CountResult:
    status: str  # "ok" | "too_few_responses"
    n_received: int
    n_respondents: int
    excluded: Excluded
    respondent_ids: list[str]
    sub_issues: list[SubIssueCount]
    excluded_ids: dict[str, list[str]]  # reason -> ids


# ---------------------------------------------------------------------------
# Majority rule
# ---------------------------------------------------------------------------


def majority_kind(
    counts: Mapping[str, int], n: int, clear: Fraction, margin: Fraction
) -> tuple[Kind, str | None]:
    """Apply the majority rule to one list of counts.

    Returns the kind and the leading id, or ``None`` when there is no clear leader.
    Ties for the top place never produce a leader.
    """
    if n <= 0:
        raise ValueError("n must be positive")
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    top_id, top = ranked[0] if ranked else (None, 0)
    second = ranked[1][1] if len(ranked) > 1 else 0
    top_share, second_share = Fraction(top, n), Fraction(second, n)

    if top > second:
        if top_share >= clear:
            return "majority", top_id
        if top_share > HALF:
            return "narrow_majority", top_id
        if top_share - second_share >= margin:
            return "plurality", top_id
    return "no_clear_majority", None


def _real_counts(stance_counts: Mapping[str, int]) -> dict[str, int]:
    return {s: c for s, c in stance_counts.items() if s not in RESERVED_STANCES}


# ---------------------------------------------------------------------------
# Whole poll
# ---------------------------------------------------------------------------


def _check_inputs(
    n_received: int,
    no_content_ids: Sequence[str],
    kept_ids: Sequence[str],
    exclusions: Mapping[str, TriageReason],
    codebook: Mapping[str, Sequence[Stance]],
    labels: Mapping[str, Mapping[str, str]],
) -> list[str]:
    if len(set(no_content_ids) | set(kept_ids)) != n_received or set(no_content_ids) & set(kept_ids):
        raise ValueError("no_content_ids and kept_ids must split the received responses exactly")
    unknown = set(exclusions) - set(kept_ids)
    if unknown:
        raise ValueError(f"exclusions name responses that were not kept: {sorted(unknown)}")

    coded = [rid for rid in kept_ids if rid not in exclusions]
    extra = set(labels) - set(coded)
    if extra:
        raise ValueError(f"labels given for responses that are not coded: {sorted(extra)}")

    valid = {sub: {s.id for s in stances} for sub, stances in codebook.items()}
    for sub, ids in valid.items():
        if not RESERVED_STANCES <= ids:
            raise ValueError(f"sub-issue {sub!r} is missing other / not_addressed")
    for rid in coded:
        per_sub = labels.get(rid)
        if per_sub is None or set(per_sub) != set(codebook):
            raise ValueError(f"response {rid!r} needs exactly one label per sub-issue")
        for sub, stance in per_sub.items():
            if stance not in valid[sub]:
                raise ValueError(f"{rid!r}: unknown stance {stance!r} in {sub!r}")
    return coded


def _count_sub_issue(
    sub: str,
    stances: Sequence[Stance],
    respondents: Sequence[str],
    labels: Mapping[str, Mapping[str, str]],
    n: int,
    settings: PipelineSettings,
) -> SubIssueCount:
    clear, margin = settings.clear_majority_exact, settings.plurality_margin_exact
    groups = {s.id: s.group for s in stances}
    counts = {s.id: 0 for s in stances}
    members: dict[str, list[str]] = {s.id: [] for s in stances}
    totals = dict.fromkeys(GROUP_TYPES, 0)
    response_groups: dict[str, str] = {}

    for rid in respondents:
        stance = labels[rid][sub]
        group = groups[stance] or NO_GROUP
        counts[stance] += 1
        members[stance].append(rid)
        response_groups[rid] = group
        if group in totals:
            totals[group] += 1

    real = _real_counts(counts)
    stance_kind, leader = majority_kind(real, n, clear, margin)
    group_result = None
    if any(g in ("for", "against") for g in groups.values()):
        sides = {"for": totals["for"], "against": totals["against"]}
        group_kind, group_leader = majority_kind(sides, n, clear, margin)
        group_result = GroupResult(
            kind=group_kind,
            group=group_leader,
            for_=totals["for"],
            against=totals["against"],
            conditional=totals["conditional"],
            alternative=totals["alternative"],
        )
    theme_kinds: dict[str, ThemeKind] = {
        s: (stance_kind if s == leader and stance_kind in LEADING_KINDS else "minority")  # type: ignore[misc]
        for s in real
    }

    return SubIssueCount(
        id=sub,
        stance_counts=counts,
        stance_members=members,
        group_totals=totals,
        not_addressed=counts[NOT_ADDRESSED],
        addressed=n - counts[NOT_ADDRESSED],
        other_count=counts[OTHER],
        stance_result=StanceResult(kind=stance_kind, stance_id=leader),
        group_result=group_result,
        theme_kinds=theme_kinds,
        response_groups=response_groups,
    )


def count_poll(
    *,
    n_received: int,
    no_content_ids: Sequence[str],
    kept_ids: Sequence[str],
    codebook: Mapping[str, Sequence[Stance]],
    labels: Mapping[str, Mapping[str, str]],
    settings: PipelineSettings,
    exclusions: Mapping[str, TriageReason] | None = None,
) -> CountResult:
    """Count a whole poll.

    ``kept_ids`` are the responses that passed Prepare and were sent to the
    grouping call. ``exclusions`` gives the reason for each one it left out;
    ``labels`` must hold one stance id per sub-issue for every other kept
    response.
    """
    exclusions = dict(exclusions or {})
    coded = _check_inputs(n_received, no_content_ids, kept_ids, exclusions, codebook, labels)

    no_position = [rid for rid in coded if all(stance == NOT_ADDRESSED for stance in labels[rid].values())]
    no_position_set = set(no_position)
    respondents = [rid for rid in coded if rid not in no_position_set]

    excluded_ids = {"no_content": list(no_content_ids)}
    for reason in TRIAGE_REASONS:
        excluded_ids[reason] = [rid for rid in kept_ids if exclusions.get(rid) == reason]
    excluded_ids["no_position"] = no_position
    excluded = Excluded(**{reason: len(ids) for reason, ids in excluded_ids.items()})
    n = n_received - excluded.total

    if n < settings.min_respondents:
        return CountResult("too_few_responses", n_received, n, excluded, respondents, [], excluded_ids)
    subs = [_count_sub_issue(sub, stances, respondents, labels, n, settings) for sub, stances in codebook.items()]
    return CountResult("ok", n_received, n, excluded, respondents, subs, excluded_ids)
