"""Poll colours and shapes: they take turns, never change, and hold nothing private."""

import xml.etree.ElementTree as ET
from collections import Counter

import pytest

from app.artwork import COLOURS, PAGE_LOOKS, SHAPES, Look, poll_look

ALL = [Look(c, s) for c in COLOURS for s in SHAPES]


def test_existing_polls_never_change_their_look():
    """A failure here means polls that already exist would change colour or shape."""
    assert [f"{poll_look(n).colour}-{poll_look(n).shape}" for n in range(14)] == [
        "yellow-rise", "pink-moons", "blue-slope", "lilac-corner", "yellow-dome", "pink-ring",
        "blue-rise", "lilac-moons", "yellow-slope", "pink-corner", "blue-dome", "lilac-ring",
        "yellow-moons", "pink-slope"]


def test_colours_take_turns():
    colours = [poll_look(n).colour for n in range(200)]
    for i in range(len(colours) - 3):
        assert len(set(colours[i:i + 4])) == 4
    assert set(Counter(colours).values()) == {50}


def test_the_first_24_polls_all_look_different():
    assert {poll_look(n) for n in range(24)} == set(ALL) and len(ALL) == 24


@pytest.mark.parametrize("look", [*ALL, *PAGE_LOOKS.values()], ids=str)
def test_markup_is_small_valid_svg_with_nothing_active(look):
    root = ET.fromstring(look.svg)
    assert root.tag == "svg" and root.get("aria-hidden") == "true" and len(look.svg) < 1_000
    assert {e.tag for e in root.iter()} <= {"svg", "circle", "path"}
    # No element ids (they could clash on a page), inline styles (the CSP refuses them), links or text.
    assert not {a for e in root.iter() for a in e.attrib} & {"id", "style", "href", "onload"}
    assert not any((e.text or "").strip() for e in root.iter()) and "{c}" not in look.svg
