"""Organiser page wording (app spec §10: wording decisions live in tested Python)."""

from datetime import UTC, date, datetime

import pytest

from app.dashboard_view import (
    all_links_used_line,
    format_date,
    format_time,
    responses_line,
    shredded_count_line,
    too_few_line,
)


@pytest.mark.parametrize("n, invited, line", [
    (0, 3, "0 of 3 responses received"),
    (1, 3, "1 of 3 responses received"),
    (1, 1, "1 of 1 response received"),
    (2, 0, "2 responses received"),
    (1, 0, "1 response received"),
])
def test_responses_line(n, invited, line):
    assert responses_line(n, invited) == line


def test_shredded_count_line():
    assert shredded_count_line(2, 3) == "2 of 3 responses received, since deleted"


@pytest.mark.parametrize("status, n, invited, shown", [
    ("open", 2, 2, True),
    ("open", 1, 2, False),
    ("open", 0, 0, False),  # a poll with no links issued
    ("closed", 2, 2, False),  # closing already happened
    ("draft", 0, 2, False),
])
def test_all_links_used_line(status, n, invited, shown):
    line = all_links_used_line(status, n, invited)
    assert (line is not None) == shown
    if shown:
        assert "Close the poll" in line


def test_too_few_line():
    assert too_few_line(5, 5) is None and too_few_line(9, 5) is None
    assert too_few_line(1, 5).startswith("Only 1 response.")
    assert too_few_line(4, 5).startswith("Only 4 responses. With fewer than 5,")
    assert "number of responses only" in too_few_line(2, 5)
    assert too_few_line(0, 5) == "No responses arrived, so there's nothing to analyse."


def test_dates_and_times():
    assert format_date(date(2026, 12, 5)) == "5 Dec 2026"
    assert format_time(datetime(2026, 12, 5, 7, 30, tzinfo=UTC)) == "5 Dec 2026, 07:30 UTC"
