import pytest

from pipeline.wording import NEAR_CUT_OFF, group_sentence, lead_sentence, level_sentence


@pytest.mark.parametrize("views, n, expected", [
    ([("Support", 20), ("Against", 10), ("Other plan", 2)], 35,
     '"Support" is the largest view, with 20 of 35 respondents (57%). Next is "Against", with 10 (29%).'),
    ([("Against", 10), ("Support", 20)], 35,  # any order
     '"Support" is the largest view, with 20 of 35 respondents (57%). Next is "Against", with 10 (29%).'),
    ([("A", 20), ("B", 20)], 40, '"A" and "B" are level, with 20 of 40 respondents each (50%).'),
    ([("A", 9), ("B", 9), ("C", 9), ("D", 3)], 30, '"A", "B" and "C" are level, with 9 of 30 respondents each (30%).'),
    ([(v, 2) for v in "ABCD"], 8, "The 4 largest views are level, with 2 of 8 respondents each (25%)."),
    ([("A", 8), ("B", 1), ("C", 1)], 10,
     '"A" is the largest view, with 8 of 10 respondents (80%). Next are "B" and "C", with 1 each (10%).'),
    ([("A", 6)] + [(v, 1) for v in "BCDE"], 10,
     '"A" is the largest view, with 6 of 10 respondents (60%). Next are 4 views, with 1 each (10%).'),
    ([("A", 7)], 7, '"A" is the largest view, with 7 of 7 respondents (100%).'),
    ([], 7, "No views were expressed on this."),
])
def test_lead_sentence(views, n, expected):
    assert lead_sentence(views, n, "plurality") == expected


def test_crossing_a_cut_off_changes_only_the_numbers():
    below, on = (lead_sentence([("A", a), ("B", 10)], 35, kind)
                 for a, kind in ((20, "narrow_majority"), (21, "majority")))  # 57% and 60%
    assert below.replace("20 of 35", "21 of 35").replace("57%", "60%") == on


@pytest.mark.parametrize("views, expected", [
    ([("Yes", 17), ("No", 16)],
     'No view is clearly ahead: "Yes" has 17 of 40 respondents (42%), then "No", with 16 (40%).'),
    ([("A", 14), ("B", 13), ("C", 13)],
     'No view is clearly ahead: "A" has 14 of 40 respondents (35%), then "B" and "C", with 13 each (32%).'),
    ([("A", 3)], 'No view is clearly ahead: "A" has 3 of 40 respondents (8%).'),
])
def test_a_close_split_never_names_a_largest_view(views, expected):
    assert lead_sentence(views, 40, "no_clear_majority") == expected


def test_level_is_named_as_a_label():
    assert level_sentence("narrow_majority") == (
        f"By Fairtake's cut-offs, this is a narrow majority, not a clear one. {NEAR_CUT_OFF}")
    assert level_sentence("no_clear_majority", checked=True) == "By Fairtake's cut-offs, there is no clear majority."


@pytest.mark.parametrize("kind, for_, against, expected", [
    ("majority", 32, 8, "Comparing those for and against, more are in favour: 32 of 40 respondents (80%) to 8 (20%). "
                        "By Fairtake's cut-offs, this is a clear majority."),
    ("plurality", 13, 18, "Comparing those for and against, more are against: 18 of 40 respondents (45%) to 13 (32%). "
                          "By Fairtake's cut-offs, the larger side is not a majority."),
    ("no_clear_majority", 20, 20, "Comparing those for and against, the two sides are level, with 20 of 40 respondents "
                                  "each (50%). By Fairtake's cut-offs, there is no clear majority."),
    ("no_clear_majority", 17, 16, "Comparing those for and against, neither side is clearly ahead: 17 of 40 respondents "
                                  "in favour (42%) and 16 against (40%). By Fairtake's cut-offs, there is no clear majority."),
    ("no_clear_majority", 0, 0, "No one was plainly for or against."),
])
def test_group_sentence(kind, for_, against, expected):
    assert group_sentence(kind, for_, against, 40, None) == expected


def test_an_unsettled_comparison_stays_unsettled():
    assert group_sentence("majority", 32, 8, 40, False) == "Comparing those for and against, the result is not settled."
