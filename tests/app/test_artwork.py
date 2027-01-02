"""Poll colours and shapes: the same poll always looks the same, and nothing private is in the markup."""

import hashlib
import uuid
import xml.etree.ElementTree as ET
from collections import Counter

import pytest

from app.artwork import COLOURS, PAGE_LOOKS, SHAPES, Look, poll_look

IDS = [uuid.UUID(hashlib.md5(f"poll {i}".encode()).hexdigest()) for i in range(600)]
ALL = [Look(c, s) for c in COLOURS for s in SHAPES]


def test_the_same_poll_always_gets_the_same_look():
    assert all(poll_look(i) == poll_look(str(i)) for i in IDS)


def test_existing_polls_never_change_their_look():
    """A failure here means polls that already exist would change colour or shape."""
    looks = ",".join(f"{poll_look(i).colour}-{poll_look(i).shape}" for i in IDS)
    assert hashlib.sha256(looks.encode()).hexdigest() == "a0978f78eff02946a94cfe8cfb3d1f1b8376bb3881549209e7905657d7800e19"


def test_every_combination_is_used_about_equally():
    counts = Counter(poll_look(i) for i in IDS)
    assert set(counts) == set(ALL) and len(ALL) == 24
    assert min(counts.values()) >= 10  # 25 expected


@pytest.mark.parametrize("look", [*ALL, *PAGE_LOOKS.values()], ids=str)
def test_markup_is_small_valid_svg_with_nothing_active(look):
    root = ET.fromstring(look.svg)
    assert root.tag == "svg" and root.get("aria-hidden") == "true" and len(look.svg) < 1_000
    assert {e.tag for e in root.iter()} <= {"svg", "circle", "path"}
    # No element ids (they could clash on a page), inline styles (the CSP refuses them), links or text.
    assert not {a for e in root.iter() for a in e.attrib} & {"id", "style", "href", "onload"}
    assert not any((e.text or "").strip() for e in root.iter()) and "{c}" not in look.svg


@pytest.mark.parametrize("not_a_poll_id", ["ada@example.test", "abcDEF_123-456789012AB", "Should the pool open?", ""])
def test_only_poll_ids_are_accepted(not_a_poll_id):
    with pytest.raises(ValueError):
        poll_look(not_a_poll_id)
