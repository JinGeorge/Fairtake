"""Hand-built pipeline reports for the report-page tests (no LLM calls).

Shapes follow the eval set: poll 3 (a 2-person minority), poll 2 (a close
split whose call isn't settled) and poll 4 (two sub-issues). Each report is
built as the pipeline returns it, with per-response ids, then stored the way
the app stores it (``app.analyse.clean_report``).

Marker strings are planted in every per-response and internal field, so a
test can check that none of them reaches a page.
"""

from __future__ import annotations

from typing import Any

from app.analyse import clean_report
from schema.report import (
    CommonGround,
    Excluded,
    GroupResult,
    Meta,
    Report,
    StanceResult,
    SubIssueReport,
    Theme,
)

INTERNAL_MARKERS = ("NOTE-MARKER", "LEAK-MARKER", "PRIVACY-MARKER", "WITHHELD-MARKER")


def ids(start: int, n: int) -> list[str]:
    return [f"r{i:02d}" for i in range(start, start + n)]


def theme(stance_id, label, group, count, n, members, *, kind="minority", summary=None, addressed=None,
          contested=0) -> Theme:
    return Theme(stance_id=stance_id, label=label, group=group,
                 summary=summary or f"People who hold {label.lower()} say so. Second sentence here.",
                 count=count, of_total=n, of_addressed=addressed or n, x_of_y=f"{count} of {n} respondents",
                 kind=kind, contested=contested, group_mismatch=0, response_ids=members)


def _meta(**kw) -> Meta:
    return Meta(notes=["NOTE-MARKER r05"], withheld_from_summary=["WITHHELD-MARKER"],
                excluded_ids={"off_topic": ["r40"]}, leak_replacements=["s1.allow.summary:LEAK-MARKER"],
                privacy_replacements=["PRIVACY-MARKER"], redactions={"abuse": 1, "identifying": 2, "injection": 0},
                **kw)


def pet_report() -> Report:
    """Poll 3: allow 32 / restrict 6 / ban 2. A clear majority, and the 2-person ban must still show."""
    n = 40
    allow, restrict, ban = ids(1, 32), ids(33, 6), ids(39, 2)
    sub = SubIssueReport(
        id="s1", description="Pet policy", not_addressed=0, addressed=n, other_count=0, contested_count=1,
        stance_result=StanceResult(kind="majority", stance_id="allow", robust=True, alt_kinds=[]),
        group_result=GroupResult(kind="majority", group="for", robust=True,
                                 **{"for": 32, "against": 8, "conditional": 0, "alternative": 0}),
        themes=[
            theme("allow", "Allow pets", "for", 32, n, allow, kind="majority", contested=1),
            theme("restrict", "Allow only small pets", "against", 6, n, restrict),
            theme("ban", "Ban all pets", "against", 2, n, ban,
                  summary="Wants no pets kept anywhere in the building."),
        ],
        common_ground=[CommonGround(point="Owners should clean up after their pets.",
                                    response_ids=allow[:5] + restrict[:3] + ban[:1])],
        response_groups={rid: "for" for rid in allow},
    )
    return Report(poll_id="pets", question="Should residents be allowed to keep pets?", status="ok",
                  n_invited=45, n_received=40, n_respondents=n, excluded=Excluded(), contested_exclusions=0,
                  sub_issues=[sub], overall_summary="overall", meta=_meta())


def dues_report() -> Report:
    """Poll 2 shape: the leading view has a narrow majority that isn't settled."""
    n = 40
    approve, reject = ids(1, 21), ids(22, 19)
    sub = SubIssueReport(
        id="s1", description="Dues increase", not_addressed=0, addressed=n, other_count=0, contested_count=3,
        stance_result=StanceResult(kind="narrow_majority", stance_id="approve", robust=False,
                                   alt_kinds=["no_clear_majority"]),
        group_result=GroupResult(kind="narrow_majority", group="for", robust=False,
                                 **{"for": 21, "against": 19, "conditional": 0, "alternative": 0}),
        themes=[theme("approve", "Approve the increase", "for", 21, n, approve, kind="narrow_majority", contested=2),
                theme("reject", "Reject the increase", "against", 19, n, reject, contested=1)],
        contested_ids=["r03", "r07", "r30"],
    )
    return Report(poll_id="dues", question="Should dues go up by 5%?", status="ok", n_invited=None,
                  n_received=42, n_respondents=n, excluded=Excluded(off_topic=1, no_position=1),
                  contested_exclusions=1, sub_issues=[sub], overall_summary="overall", meta=_meta(run_index=2))


def parking_report() -> Report:
    """Poll 4 shape: two sub-issues, each with its own result and no overall winner."""
    n = 40
    limit_sub = SubIssueReport(
        id="limit", description="Time limits on visitor parking", not_addressed=4, addressed=36, other_count=1,
        contested_count=0,
        stance_result=StanceResult(kind="majority", stance_id="yes_limit", robust=True, alt_kinds=[]),
        themes=[theme("yes_limit", "Bring in time limits", "for", 30, n, ids(1, 30), kind="majority", addressed=36),
                theme("no_limit", "No time limits", "against", 5, n, ids(31, 5), addressed=36)],
        other_ids=["r36"], not_addressed_ids=ids(37, 4),
    )
    fines_sub = SubIssueReport(
        id="fines", description="Fines for overstaying", not_addressed=0, addressed=n, other_count=0,
        contested_count=0,
        stance_result=StanceResult(kind="no_clear_majority", stance_id=None, robust=True, alt_kinds=[]),
        themes=[theme("fines", "Fine overstayers", "for", 18, n, ids(1, 18), kind="plurality"),
                theme("no_fines", "No fines", "against", 16, n, ids(19, 16)),
                theme("warn", "Warnings first", "conditional", 6, n, ids(35, 6))],
    )
    return Report(poll_id="parking", question="What should the parking rules be?", status="ok", n_invited=40,
                  n_received=40, n_respondents=n, excluded=Excluded(), sub_issues=[limit_sub, fines_sub],
                  overall_summary="overall", meta=_meta())


def too_few_report() -> Report:
    return Report(poll_id="tiny", question="Tiny poll?", status="too_few_responses", n_invited=10, n_received=3,
                  n_respondents=3, excluded=Excluded(), overall_summary="overall", meta=_meta())


def stored(report: Report, run_index: int | None = None) -> dict[str, Any]:
    return clean_report(report, run_index or report.meta.run_index)
