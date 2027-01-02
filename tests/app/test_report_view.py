"""Report view models (app spec §8, §11 step 4). Pure Python, no database."""

from report_samples import dues_report, parking_report, pet_report, stored, too_few_report

from app.report_view import READ_ONCE, details_view, first_sentence, load_report, plain_result, simple_view
from pipeline.config import load_config
from pipeline.wording import NEAR_CUT_OFF

PIPE = load_config().pipeline


def _simple(report, question="Fallback question?"):
    return simple_view(load_report(stored(report)), question)


def _details(report, reason=None):
    return details_view(load_report(stored(report)), "Fallback question?", PIPE, reason)


def test_every_view_appears_including_a_two_person_minority():
    view = _simple(pet_report())
    (sub,) = view.sub_issues
    assert [b.label for b in sub.bars] == ["Allow pets", "Allow only small pets", "Ban all pets"]
    ban = sub.bars[-1]
    assert ban.x_of_y == "2 of 40 respondents" and ban.percent == 5
    assert ban.reason == "Wants no pets kept anywhere in the building."
    assert sub.bars[0].reason == "People who hold allow pets say so."  # first sentence only


def test_question_and_respondent_line():
    view = _simple(pet_report())
    assert view.question == "Should residents be allowed to keep pets?"
    assert view.respondents_line == "45 links were issued; 40 usable responses came back."
    assert _simple(dues_report()).respondents_line == "40 members gave a view."


def test_question_falls_back_to_the_poll_when_the_report_has_none():
    report = pet_report()
    report.question = None
    assert _simple(report, "From the poll row?").question == "From the poll row?"


def test_the_result_leads_with_counts_and_the_level_is_only_in_the_details():
    result = _simple(pet_report()).sub_issues[0].result
    assert result == ('"Allow pets" is the largest view, with 32 of 40 respondents (80%). '
                      'Next is "Allow only small pets", with 6 (15%).')
    detail = _details(pet_report()).sub_issues[0]
    assert detail.result == result
    assert detail.level_line == "By Fairtake's cut-offs, this is a clear majority."  # two readings agreed


def test_an_unsettled_call_is_never_stated_as_settled():
    view = _simple(dues_report())
    result = view.sub_issues[0].result
    assert result == ('"Approve the increase" is the largest view, but 3 responses were hard to classify, '
                      "so it isn't clear whether this is a majority.")
    assert "narrow majority" not in result and "clear majority favours" not in result
    detail = _details(dues_report()).sub_issues[0]
    assert detail.result == ('"Approve the increase" is the largest view, but 3 responses were hard to classify. '
                             "Depending on how they are counted, the result is a narrow majority or no clear majority.")
    assert detail.level_line is None  # never stated as a plain fact
    assert detail.robustness.startswith("Not settled")
    assert "no clear majority" in detail.robustness


def _variants_only(report):
    result = report.sub_issues[0].stance_result
    result.kind, result.alt_kinds, result.unsettled_by = "narrow_majority", ["majority"], ["variants"]
    report.sub_issues[0].contested_count = 0
    return report


def test_a_call_unsettled_by_variants_names_that_reason():
    simple = _simple(_variants_only(dues_report())).sub_issues[0].result
    assert simple == ('"Approve the increase" is the largest view, but some smaller views are close variants of it, '
                      "so it isn't clear whether this is a clear majority or a narrow one.")
    detail = _details(_variants_only(dues_report())).sub_issues[0]
    assert "hard to classify" not in detail.result and "close variants of it" in detail.result
    assert detail.robustness.startswith("Not settled: some smaller views are close variants of the largest one")
    assert "disagreed on" not in detail.robustness


def test_a_call_unsettled_by_labels_and_variants_names_both():
    report = dues_report()
    report.sub_issues[0].stance_result.unsettled_by = ["labels", "variants"]
    detail = _details(report).sub_issues[0]
    assert "3 responses were hard to classify and some smaller views are close variants of it" in detail.result
    assert detail.robustness.startswith("Not settled: the two passes disagreed on 3 responses; and some smaller")


def test_narrow_majority_keeps_its_hedge():
    report = dues_report()
    report.sub_issues[0].stance_result.robust = True
    report.sub_issues[0].stance_result.alt_kinds = []
    assert _simple(report).sub_issues[0].result == (
        '"Approve the increase" is the largest view, with 21 of 40 respondents (52%). '
        'Next is "Reject the increase", with 19 (48%).')
    assert "a narrow majority, not a clear one" in _details(report).sub_issues[0].level_line


def test_unsettled_wording_depends_on_which_outcomes_are_possible():
    sub = dues_report().sub_issues[0]
    sub.stance_result.kind, sub.stance_result.alt_kinds = "majority", ["narrow_majority"]
    assert plain_result(sub).endswith("whether this is a clear majority or a narrow one.")
    sub.stance_result.kind, sub.stance_result.alt_kinds = "plurality", ["no_clear_majority"]
    assert plain_result(sub).endswith("whether it is clearly ahead of the others.")


def test_several_sub_issues_each_get_their_own_result_and_no_overall_winner():
    view = _simple(parking_report())
    assert [s.heading for s in view.sub_issues] == ["Time limits on visitor parking", "Fines for overstaying"]
    limit, fines = view.sub_issues
    assert limit.result.startswith('"Bring in time limits" is the largest view, with 30 of 40 respondents (75%).')
    assert fines.result == ('No view is clearly ahead: "Fine overstayers" has 18 of 40 respondents (45%), '
                            'then "No fines", with 16 (40%).')
    assert [b.label for b in fines.bars] == ["Fine overstayers", "No fines", "Warnings first"]
    assert limit.not_addressed_line == "4 respondents didn't address this."
    assert limit.other_line == "1 respondent gave a view that fits none of these."


def test_single_sub_issue_has_no_heading():
    assert _simple(pet_report()).sub_issues[0].heading is None


def test_shared_across_views_says_who_shares_it():
    (point,) = _simple(pet_report()).sub_issues[0].shared
    assert point.point == "Owners should clean up after their pets."
    assert point.who == "9 respondents who are in favour or against"
    assert "most" not in point.who.lower()


def test_not_counted_line():
    assert _simple(dues_report()).not_counted_line == "2 responses weren't counted (empty, off-topic or no clear view)."
    assert _simple(pet_report()).not_counted_line is None


def test_run_line_and_rerun_reason():
    assert _simple(dues_report()).run_line.startswith("This is analysis run 2.")
    assert _simple(pet_report()).run_line is None
    details = _details(dues_report(), "Two responses were missing")
    assert details.rerun_reason == "Two responses were missing"
    assert _details(pet_report(), "ignored on run 1").rerun_reason is None


def test_respondent_line_singular():
    report = too_few_report()
    report.n_invited = report.n_received = 1
    assert _simple(report).respondents_line == "1 link was issued; 1 response came back."


def test_too_few_responses_shows_the_count_only():
    report = too_few_report()
    report.n_received, report.excluded.no_content = 4, 1  # one of the four was empty
    view = _simple(report)
    assert view.too_few and view.sub_issues == []
    assert view.respondents_line == "10 links were issued; 4 responses came back."  # received, not "usable"
    assert view.too_few_line.startswith("4 responses were received.")
    assert "usable" not in view.respondents_line + view.too_few_line
    details = _details(report)
    assert details.too_few and details.sub_issues == []
    # Count only: no breakdown that could point at someone in a tiny group (§3.6).
    assert details.excluded == [] and details.excluded_total == 0 and details.redactions == []
    assert "no summary was written" in details.how_made  # below the gate the AI may never have run
    assert details.contested_exclusions_line is None
    assert details.leak_replacements == 0 and details.privacy_replacements == 0


def test_details_show_both_denominators_and_the_side_level_call():
    limit = _details(parking_report()).sub_issues[0]
    row = limit.rows[0]
    assert row.of_total == "30 of 40 (75%)" and row.of_addressed == "30 of 36 (83%)"
    assert limit.addressed_line == "36 of 40 respondents addressed this; 4 didn't."
    pets = _details(pet_report()).sub_issues[0]
    assert pets.rows[0].of_addressed is None  # everyone addressed it
    assert pets.sides.for_ == 32 and pets.sides.against == 8
    assert pets.sides.sentence == (
        "Comparing those for and against, more are in favour: 32 of 40 respondents (80%) to 8 (20%). "
        "By Fairtake's cut-offs, this is a clear majority.")
    assert pets.robustness.startswith("Settled")


def test_details_counts_and_terms():
    view = _details(dues_report())
    assert dict(view.excluded) == {"off-topic": 1, "no clear view": 1}
    assert view.contested_exclusions_line == "1 response could reasonably have been counted or left out."
    assert view.leak_replacements == 1 and view.privacy_replacements == 1
    assert [n for _, n in view.redactions] == [1, 2]  # zero counts are left out
    assert view.terms[0].meaning == "one view is held by at least 60% of respondents"
    assert "twice" in view.how_made and "Code" in view.how_made


def test_first_sentence():
    assert first_sentence("One. Two.") == "One."
    assert first_sentence("Ends without a stop") == "Ends without a stop"
    assert first_sentence("") == ""


def _read_once(report):
    """The report as the single mode makes it: one reading, so nothing about how settled it is."""
    report.meta.mode = "single"
    for sub in report.sub_issues:
        sub.contested_count = None
        sub.stance_result.robust, sub.stance_result.alt_kinds, sub.stance_result.unsettled_by = None, None, None
        if sub.group_result:
            sub.group_result.robust = None
        for t in sub.themes:
            t.contested = None
    return report


def test_a_report_read_once_says_it_was_not_checked():
    assert _simple(_read_once(pet_report())).certainty_line == READ_ONCE
    view = _details(_read_once(pet_report()))
    assert view.sub_issues[0].robustness == f"Not checked. {READ_ONCE}"
    assert not view.sub_issues[0].show_contested
    assert view.sub_issues[0].level_line == f"By Fairtake's cut-offs, this is a clear majority. {NEAR_CUT_OFF}"
    assert "once" in view.how_made and "twice" not in view.how_made and "two" not in view.how_made


def test_a_two_pass_report_keeps_its_wording():
    # Reports stored before modes existed have meta.mode None.
    for mode in (None, "full"):
        report = pet_report()
        report.meta.mode = mode
        assert _simple(report).certainty_line is None
        view = _details(report)
        assert view.sub_issues[0].show_contested and view.sub_issues[0].robustness.startswith("Settled")
        assert "twice" in view.how_made


def test_a_small_poll_has_no_certainty_line():
    assert _simple(_read_once(too_few_report())).certainty_line is None


def test_group_flags_on_an_old_report_are_still_explained():
    report = pet_report()
    assert _details(report).sub_issues[0].sides.flag_sentence is None
    report.sub_issues[0].group_flags = ["allow"]
    assert "did not fit the for/against grouping" in _details(report).sub_issues[0].sides.flag_sentence


def test_an_open_poll_says_anyone_could_answer():
    report = load_report(stored(dues_report())).model_copy(update={"n_invited": None})
    line = f"Open to anyone with the link; {report.n_respondents} usable responses came back."
    assert simple_view(report, "Q?", anyone=True).respondents_line == line
    assert details_view(report, "Q?", PIPE, anyone=True).respondents_line == line
