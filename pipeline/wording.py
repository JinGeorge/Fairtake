"""Fixed wording used by the headline template, the renderer and the report pages.

Kept in one place so a result is always described the same way: the counts first,
and the majority level after them, as a label that depends on cut-offs (spec §27).
"""

from __future__ import annotations

from collections.abc import Sequence

KIND_PHRASE = {
    "majority": "a clear majority",
    "narrow_majority": "a narrow majority, not a clear one",
    "plurality": "the largest view but not a majority",
    "no_clear_majority": "no clear majority",
}

LEVEL_PHRASE = {
    "majority": "this is a clear majority",
    "narrow_majority": "this is a narrow majority, not a clear one",
    "plurality": "this is the largest view but not a majority",
    "no_clear_majority": "there is no clear majority",
}
NEAR_CUT_OFF = "If a count is near a cut-off, a few responses read differently could change that label."
MAX_NAMED = 3  # more views than this with the same count are counted, not named

GROUP_FALLBACK = {
    "for": "Supports the proposal",
    "against": "Opposes the proposal",
    "conditional": "Supports with conditions",
    "alternative": "Proposes a different approach",
    None: "A distinct view",
}


GROUP_FLAG_SENTENCE = (
    "Some responses did not fit the for/against grouping of their view, "
    "so the totals for and against are less certain."
)


def contested_exclusions_sentence(k: int) -> str:
    if k == 1:
        return "1 response could reasonably have been counted or left out."
    return f"{k} responses could reasonably have been counted or left out."


def respondents(n: int) -> str:
    return "respondent" if n == 1 else "respondents"


def percent(count: int, total: int) -> int:
    return round(100 * count / total) if total else 0


def _names(labels: Sequence[str]) -> str:
    quoted = [f'"{label}"' for label in labels]
    return quoted[0] if len(quoted) == 1 else f"{', '.join(quoted[:-1])} and {quoted[-1]}"


def lead_sentence(views: Sequence[tuple[str, int]], n: int, kind: str) -> str:
    """The result as counts: the largest view and the next one. ``views`` are (label, count) pairs.

    The majority cut-offs don't change this wording, only the numbers in it. The one exception is
    ``no_clear_majority``: a close split never names a largest view, because one or two responses
    read differently could make it the wrong one.
    """
    if not views:
        return "No views were expressed on this."
    counts = sorted({count for _, count in views}, reverse=True)
    top = [label for label, count in views if count == counts[0]]
    share = f"{counts[0]} of {n} {respondents(n)}"
    if len(top) > 1:
        who = _names(top) if len(top) <= MAX_NAMED else f"The {len(top)} largest views"
        return f"{who} are level, with {share} each ({percent(counts[0], n)}%)."
    following = ""
    if len(counts) > 1:
        after = [label for label, count in views if count == counts[1]]
        who = _names(after) if len(after) <= MAX_NAMED else f"{len(after)} views"
        each = " each" if len(after) > 1 else ""
        following = f"{who}, with {counts[1]}{each} ({percent(counts[1], n)}%)"
        verb = "are" if len(after) > 1 else "is"
    if kind == "no_clear_majority":
        text = f"No view is clearly ahead: {_names(top)} has {share} ({percent(counts[0], n)}%)"
        return f"{text}, then {following}." if following else f"{text}."
    text = f"{_names(top)} is the largest view, with {share} ({percent(counts[0], n)}%)."
    return f"{text} Next {verb} {following}." if following else text


def level_sentence(kind: str, checked: bool = False) -> str:
    """The majority level, named as a label. ``checked``: two readings gave the same level (older reports)."""
    text = f"By Fairtake's cut-offs, {LEVEL_PHRASE[kind]}."
    return text if checked else f"{text} {NEAR_CUT_OFF}"


def unsettled_reason(reasons: list[str] | None) -> str:
    """Short reason for a result that is not settled, for the result line (two-pass reports only)."""
    causes = []
    if not reasons or "labels" in reasons:
        causes.append("some responses were hard to classify")
    if reasons and "variants" in reasons:
        causes.append("some smaller views are close variants of the largest")
    return " and ".join(causes)


def group_sentence(kind: str, for_: int, against: int, n: int, robust: bool | None) -> str:
    """The for/against comparison: counts first, then the level."""
    if robust is False:
        return "Comparing those for and against, the result is not settled."
    if not for_ and not against:
        return "No one was plainly for or against."
    if for_ == against:
        counts = f"the two sides are level, with {for_} of {n} {respondents(n)} each ({percent(for_, n)}%)"
    elif kind == "no_clear_majority":
        counts = (f"neither side is clearly ahead: {for_} of {n} {respondents(n)} in favour ({percent(for_, n)}%) "
                  f"and {against} against ({percent(against, n)}%)")
    else:
        side = "in favour" if for_ > against else "against"
        more, fewer = max(for_, against), min(for_, against)
        counts = (f"more are {side}: {more} of {n} {respondents(n)} ({percent(more, n)}%) "
                  f"to {fewer} ({percent(fewer, n)}%)")
    level = "the larger side is not a majority" if kind == "plurality" else LEVEL_PHRASE[kind]
    return f"Comparing those for and against, {counts}. By Fairtake's cut-offs, {level}."
