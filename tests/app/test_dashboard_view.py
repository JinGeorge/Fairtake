"""Organiser page wording (app spec §10: wording decisions live in tested Python)."""

from datetime import UTC, date, datetime

import pytest

from app.dashboard_view import format_date, format_time, responses_line, shredded_count_line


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


def test_dates_and_times():
    assert format_date(date(2026, 12, 5)) == "5 Dec 2026"
    assert format_time(datetime(2026, 12, 5, 7, 30, tzinfo=UTC)) == "5 Dec 2026, 07:30 UTC"
