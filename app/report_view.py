"""Turn a stored report into what the report pages show (app spec §8, §10).

All wording, ordering and arithmetic happen here, in tested Python; the
templates only display these view models. Nothing here calls an LLM: the
result sentences come from fixed templates, so the hedges always survive.

Never shown (§8.3): response text or quotes, response ids, per-response labels
or groups. The stored report has none of these (``app.analyse.clean_report``),
and these models carry none either.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel

from pipeline.config import PipelineSettings
from pipeline.wording import (
    GROUP_FLAG_SENTENCE,
    KIND_PHRASE,
    contested_exclusions_sentence,
    group_sentence,
    lead_sentence,
    level_sentence,
    percent,
    respondents,
)
from schema.report import GROUP_TYPES, Report, SubIssueReport

MAJORITY_KINDS = {"majority", "narrow_majority"}

# Possible outcomes of an unsettled call, named without embedded hedges so a list of them reads cleanly.
OUTCOME_NAME = {
    "majority": "a clear majority",
    "narrow_majority": "a narrow majority",
    "plurality": "the largest view without a majority",
    "no_clear_majority": "no clear majority",
}

# Who shares a common-ground point, by the group types of their views.
GROUP_PHRASE = {
    "for": "in favour",
    "against": "against",
    "conditional": "in favour with conditions",
    "alternative": "proposing a different approach",
}
SIDE_NAME = {
    "for": "For",
    "against": "Against",
    "conditional": "For, with conditions",
    "alternative": "A different approach",
    None: "",
}
THEME_KIND_NAME = {
    "majority": "majority",
    "narrow_majority": "narrow majority",
    "plurality": "largest view",
    "minority": "",
}
EXCLUSION_NAME = {
    "no_content": "empty or too short",
    "off_topic": "off-topic",
    "low_content": "too little to go on",
    "no_position": "no clear view",
}
REDACTION_NAME = {
    "names": "people's names",
    "identifying": "identifying details (names, unit numbers, contacts)",
    "abuse": "abusive wording",
    "injection": "instructions aimed at the AI",
}
HOW_MADE = (
    "An AI read each response and labelled which view it holds, twice, in two independent passes. "
    "Code, not the AI, did all the counting, the majority calls and the check on labels the two passes "
    "disagreed on. Nobody, including the organiser, saw individual responses."
)
HOW_MADE_SINGLE = (
    "An AI read the responses once and sorted them into the views people hold. Code, not the AI, did all the "
    "counting and the majority calls. An AI then wrote the summaries, and the finished text was checked for "
    "identifying details. Nobody, including the organiser, saw individual responses."
)
HOW_MADE_TOO_FEW = ("There were too few usable responses to report views, so no summary was written. "
                    "Nobody, including the organiser, saw individual responses.")
READ_ONCE = ("An AI read each response once, and its sorting wasn't double-checked. If the numbers are close, "
             "a few responses read differently could change the result.")
TOO_FEW = "That is too few to report views without risking identifying anyone, so only the count is shown."

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")


def first_sentence(text: str) -> str:
    text = " ".join(text.split())
    return _SENTENCE_END.split(text, maxsplit=1)[0] if text else ""


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _join_or(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return f"{', '.join(items[:-1])} or {items[-1]}"


# ---------------------------------------------------------------------------
# View models
# ---------------------------------------------------------------------------


class Bar(BaseModel):
    label: str
    x_of_y: str  # "6 of 40 respondents"
    percent: int  # of all respondents, for the bar width
    count: int  # shown on top of the tower
    tower: int  # the tower's height in pixels
    reason: str  # one line on why people hold it


TOWER_HEIGHT = 300  # pixels, for the largest view in the whole report


def tower_height(count: int, largest: int) -> int:
    """One scale for every question in a report, so equal counts always look equal."""
    return max(round(TOWER_HEIGHT * count / largest), 3) if largest else 0


class SharedPoint(BaseModel):
    point: str
    who: str | None  # "9 respondents who are against or in favour with conditions"


class SimpleSubIssue(BaseModel):
    heading: str | None  # only when the poll has several sub-issues
    result: str
    bars: list[Bar]
    other_line: str | None
    not_addressed_line: str | None
    shared: list[SharedPoint]


class SimpleReportView(BaseModel):
    question: str
    respondents_line: str
    too_few: bool
    too_few_line: str | None
    sub_issues: list[SimpleSubIssue]
    not_counted_line: str | None
    certainty_line: str | None = None  # shown when nothing checked how settled the results are
    run_line: str | None


class DetailRow(BaseModel):
    label: str
    side: str
    count: int
    of_total: str  # "6 of 40 (15%)"
    of_addressed: str | None  # only when some respondents didn't address the sub-issue
    kind: str
    contested: int | None


class SideCounts(BaseModel):
    for_: int
    against: int
    conditional: int
    alternative: int
    sentence: str
    flag_sentence: str | None


class DetailSubIssue(BaseModel):
    heading: str
    addressed_line: str
    result: str  # the leading views as counts; for an unsettled call, why it isn't settled
    level_line: str | None  # the stance-level call as a label; None when unsettled or there are no views
    result_kind: str
    robustness: str
    show_contested: bool  # false when each response was read once: there is nothing to show
    rows: list[DetailRow]
    sides: SideCounts | None
    other_line: str | None


class Term(BaseModel):
    term: str
    meaning: str


class DetailsReportView(BaseModel):
    question: str
    respondents_line: str
    too_few: bool
    too_few_line: str | None
    sub_issues: list[DetailSubIssue]
    excluded: list[tuple[str, int]]
    excluded_total: int
    contested_exclusions_line: str | None
    redactions: list[tuple[str, int]]
    leak_replacements: int
    privacy_replacements: int
    terms: list[Term]
    how_made: str
    run_line: str | None
    rerun_reason: str | None


# ---------------------------------------------------------------------------
# Shared pieces
# ---------------------------------------------------------------------------


def _respondents_line(report: Report, anyone: bool = False) -> str:
    """Counts links, not people: the app can't tell who used a link (app spec §3)."""
    issued = _plural(report.n_invited or 0, "link was", "links were") + " issued"
    if report.status != "ok":  # stopped by the size gate: say how many arrived, not how many were usable
        n = report.n_received
        if report.n_invited:
            return f"{issued}; {_plural(n, 'response', 'responses')} came back."
        if anyone:
            return f"Open to anyone with the link; {_plural(n, 'response', 'responses')} came back."
        return f"{_plural(n, 'member', 'members')} responded."
    n = report.n_respondents
    if report.n_invited:
        return f"{issued}; {_plural(n, 'usable response', 'usable responses')} came back."
    if anyone:
        return f"Open to anyone with the link; {_plural(n, 'usable response', 'usable responses')} came back."
    return f"{_plural(n, 'member', 'members')} gave a view."


def _too_few_line(report: Report) -> str:
    return f"{_plural(report.n_received, 'response was', 'responses were')} received. {TOO_FEW}"


def _run_line(report: Report) -> str | None:
    run = report.meta.run_index
    return f"This is analysis run {run}. The poll was analysed again after its first report." if run > 1 else None


def _lead_label(sub: SubIssueReport) -> str | None:
    lead_id = sub.stance_result.stance_id or (sub.themes[0].stance_id if sub.themes else None)
    return next((t.label for t in sub.themes if t.stance_id == lead_id), None)


def _lead_sentence(sub: SubIssueReport) -> str:
    return lead_sentence([(t.label, t.count) for t in sub.themes], sub.themes[0].of_total,
                         sub.stance_result.kind)


def _reasons(sub: SubIssueReport) -> tuple[bool, bool]:
    """(labels, variants): why an unsettled call is unsettled. Reports from before v2.4 carry no
    reason, and then the cause was always labels."""
    by = sub.stance_result.unsettled_by
    return (not by or "labels" in by), bool(by and "variants" in by)


VARIANTS_CAUSE = "some smaller views are close variants of it"


def plain_result(sub: SubIssueReport) -> str:
    """The result for the simple view, as counts (pipeline spec §27). The majority level is on the details
    page only. A call that isn't settled is never stated as settled."""
    result = sub.stance_result
    lead = _lead_label(sub)
    if not sub.themes:
        return "No views were expressed on this."
    if result.robust is False and lead:
        kinds = {result.kind, *(result.alt_kinds or [])}
        hard = _plural(sub.contested_count or 0, "response was", "responses were")
        if kinds & MAJORITY_KINDS and kinds - MAJORITY_KINDS:
            doubt = "whether this is a majority"
        elif kinds <= MAJORITY_KINDS:
            doubt = "whether this is a clear majority or a narrow one"
        else:
            doubt = "whether it is clearly ahead of the others"
        labels, variants = _reasons(sub)
        causes = [f"{hard} hard to classify"] if labels and sub.contested_count else []
        if variants:
            causes.append(VARIANTS_CAUSE)
        if causes:
            return f'"{lead}" is the largest view, but {" and ".join(causes)}, so it isn\'t clear {doubt}.'
        return f'"{lead}" is the largest view, but it isn\'t clear {doubt}.'
    return _lead_sentence(sub)


def detailed_result(sub: SubIssueReport) -> str:
    result = sub.stance_result
    lead = _lead_label(sub)
    if not sub.themes:
        return "No views were expressed on this."
    if result.robust is False and lead:
        hard = _plural(sub.contested_count or 0, "response was", "responses were")
        outcomes = _join_or([OUTCOME_NAME[k] for k in dict.fromkeys([result.kind, *(result.alt_kinds or [])])])
        labels, variants = _reasons(sub)
        causes = ([f"{hard} hard to classify"] if labels else []) + ([VARIANTS_CAUSE] if variants else [])
        return (f'"{lead}" is the largest view, but {" and ".join(causes)}. '
                f"Depending on how they are counted, the result is {outcomes}.")
    return _lead_sentence(sub)


def _level_line(sub: SubIssueReport) -> str | None:
    result = sub.stance_result
    if not sub.themes or result.robust is False:
        return None
    return level_sentence(result.kind, checked=result.robust is True)


def _robustness(sub: SubIssueReport) -> str:
    result = sub.stance_result
    contested = sub.contested_count
    if result.robust is None or contested is None:
        return f"Not checked. {READ_ONCE}"
    labels = _plural(contested, "response", "responses")
    if result.robust:
        if not contested:
            return "Settled: both passes labelled every counted response the same way."
        return (f"Settled: the two passes disagreed on {labels}, and the result is the same "
                "whichever way they are counted.")
    alts = " or ".join(KIND_PHRASE[k] for k in (result.alt_kinds or []))
    tail = f" Depending on how they are counted, it could also be {alts}." if alts else ""
    by_labels, by_variants = _reasons(sub)
    causes = []
    if by_labels:
        causes.append(f"the two passes disagreed on {labels}")
    if by_variants:
        causes.append("some smaller views are close variants of the largest one, and counting them together "
                      "gives a different result")
    if by_labels and not by_variants:
        return f"Not settled: {causes[0]}, and that could change the result.{tail}"
    return f"Not settled: {'; and '.join(causes)}.{tail}"


def _certainty_line(report: Report) -> str | None:
    unchecked = any(s.themes and s.stance_result.robust is None for s in report.sub_issues)
    return READ_ONCE if unchecked else None


def _who_shares(point: Any, labels: dict[str, str]) -> str | None:
    n = point.n_respondents
    if not n:
        return None
    if point.groups and len(point.groups) >= 2:
        sides = _join_or([GROUP_PHRASE[g] for g in GROUP_TYPES if g in point.groups])
        return f"{n} {respondents(n)} who are {sides}"
    names = [labels[s] for s in (point.stance_ids or []) if s in labels]
    if len(names) >= 2:
        return f"{n} {respondents(n)} holding different views: {'; '.join(names)}"
    return f"{n} {respondents(n)}"


def _other_line(sub: SubIssueReport) -> str | None:
    k = sub.other_count
    return f"{_plural(k, 'respondent', 'respondents')} gave a view that fits none of these." if k else None


def _not_addressed_line(sub: SubIssueReport) -> str | None:
    k = sub.not_addressed
    return f"{_plural(k, 'respondent', 'respondents')} didn't address this." if k else None


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


def load_report(report_json: dict[str, Any]) -> Report:
    return Report.model_validate(report_json)


def simple_view(report: Report, question: str, anyone: bool = False) -> SimpleReportView:
    """The default page at the report link (§8.1)."""
    question = report.question or question
    if report.status != "ok":
        return SimpleReportView(question=question, respondents_line=_respondents_line(report, anyone), too_few=True,
                                too_few_line=_too_few_line(report), sub_issues=[], not_counted_line=None,
                                run_line=_run_line(report))
    several = len(report.sub_issues) > 1
    n = report.n_respondents
    largest = max((t.count for sub in report.sub_issues for t in sub.themes), default=0)
    subs = []
    for sub in report.sub_issues:
        labels = {t.stance_id: t.label for t in sub.themes}
        bars = [Bar(label=t.label, x_of_y=t.x_of_y, percent=percent(t.count, n), count=t.count,
                    tower=tower_height(t.count, largest), reason=first_sentence(t.summary)) for t in sub.themes]
        shared = [SharedPoint(point=p.point, who=_who_shares(p, labels)) for p in sub.common_ground]
        subs.append(SimpleSubIssue(heading=sub.description if several else None, result=plain_result(sub),
                                   bars=bars, other_line=_other_line(sub),
                                   not_addressed_line=_not_addressed_line(sub), shared=shared))
    total = report.excluded.total
    not_counted = (f"{_plural(total, 'response', 'responses')} "
                   f"{'wasn' if total == 1 else 'weren'}'t counted (empty, off-topic or no clear view).") if total else None
    return SimpleReportView(question=question, respondents_line=_respondents_line(report, anyone), too_few=False,
                            too_few_line=None, sub_issues=subs, not_counted_line=not_counted,
                            certainty_line=_certainty_line(report),
                            run_line=_run_line(report))


def _terms(settings: PipelineSettings) -> list[Term]:
    clear = round(settings.clear_majority * 100)
    margin = round(settings.plurality_margin * 100)
    return [
        Term(term="Clear majority", meaning=f"one view is held by at least {clear}% of respondents"),
        Term(term="Narrow majority", meaning=f"one view is held by more than 50% but less than {clear}%"),
        Term(term="Largest view", meaning=f"no majority, but one view leads the next by at least {margin} points"),
        Term(term="No clear majority", meaning="none of the above"),
        Term(term="Of all respondents / of those who addressed it",
             meaning="the first counts everyone who gave a usable response; the second only those who "
                     "said something about this part of the question"),
    ]


def _detail_sub(sub: SubIssueReport, n: int) -> DetailSubIssue:
    rows = [
        DetailRow(
            label=t.label, side=SIDE_NAME[t.group], count=t.count,
            of_total=f"{t.count} of {n} ({percent(t.count, n)}%)",
            of_addressed=(f"{t.count} of {t.of_addressed} ({percent(t.count, t.of_addressed)}%)"
                          if sub.not_addressed else None),
            kind=THEME_KIND_NAME[t.kind], contested=t.contested,
        )
        for t in sub.themes
    ]
    g = sub.group_result
    sides = None
    if g is not None:
        sides = SideCounts(for_=g.for_, against=g.against, conditional=g.conditional, alternative=g.alternative,
                           sentence=group_sentence(g.kind, g.for_, g.against, n, g.robust),
                           flag_sentence=GROUP_FLAG_SENTENCE if sub.group_flags else None)
    addressed = f"{sub.addressed} of {n} respondents addressed this"
    if sub.not_addressed:
        addressed += f"; {sub.not_addressed} didn't"
    return DetailSubIssue(heading=sub.description, addressed_line=addressed + ".", result=detailed_result(sub),
                          level_line=_level_line(sub),
                          result_kind=KIND_PHRASE[sub.stance_result.kind], robustness=_robustness(sub),
                          show_contested=sub.contested_count is not None, rows=rows, sides=sides, other_line=_other_line(sub))


def details_view(report: Report, question: str, settings: PipelineSettings,
                 rerun_reason: str | None = None, anyone: bool = False) -> DetailsReportView:
    """The details page: both denominators, side-level calls, robustness, how it was made (§8.2)."""
    question = report.question or question
    ok = report.status == "ok"
    # A small poll shows its count only (§3.6, §7.5): in a group of four, even
    # "1 off-topic" or "abusive wording, in 1 place" can point at a person.
    excluded = [(EXCLUSION_NAME[k], v) for k, v in report.excluded.model_dump().items() if v] if ok else []
    redactions = [(REDACTION_NAME.get(k, k.replace("_", " ")), v)
                  for k, v in report.meta.redactions.items() if v] if ok else []
    k = report.contested_exclusions if ok else None
    how_made = HOW_MADE_SINGLE if report.meta.mode == "single" else HOW_MADE
    return DetailsReportView(
        question=question,
        respondents_line=_respondents_line(report, anyone),
        too_few=not ok,
        too_few_line=None if ok else _too_few_line(report),
        sub_issues=[_detail_sub(s, report.n_respondents) for s in report.sub_issues] if ok else [],
        excluded=excluded,
        excluded_total=report.excluded.total if ok else 0,
        contested_exclusions_line=contested_exclusions_sentence(k) if k else None,
        redactions=redactions,
        leak_replacements=len(report.meta.leak_replacements) if ok else 0,
        privacy_replacements=len(report.meta.privacy_replacements) if ok else 0,
        terms=_terms(settings),
        how_made=how_made if ok else HOW_MADE_TOO_FEW,
        run_line=_run_line(report),
        rerun_reason=rerun_reason if report.meta.run_index > 1 else None,
    )
