"""The colour and shape of each poll's block (UIDesign.md, "Colours and shapes").

``poll_look(poll_id)`` picks one of four colours and one of six shapes from the
poll's id. The same id always gives the same pair, on every page and device, so
nothing is stored. The id is hashed first and never appears in the markup. Only
ever pass a poll's id: never a link token, an email address, a question or
anything a member wrote.

Changing ``COLOURS``, ``SHAPES`` (or their order) or the hash changes the look
of existing polls. ``tests/app/test_artwork.py`` fails if that happens.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass

from markupsafe import Markup

# Block colour (the CSS class ``block-<name>``) and the strong colour of its shape.
COLOURS = {"yellow": "#FF6B3D", "pink": "#D93A7C", "blue": "#2B62D9", "lilac": "#6B3FD1"}

# Each fits a 200 x 200 square and touches its bottom right corner. {c} is the strong colour.
# Abstract on purpose: none may look like a chart, a tick, a cross or a person.
SHAPES = {
    "rise": '<path d="M200 0A200 200 0 0 0 0 200H200Z" fill="{c}"/><circle cx="62" cy="62" r="34" fill="#fff"/>',
    "moons": '<path d="M200 20A90 90 0 0 0 200 200Z" fill="{c}"/><path d="M110 200A55 55 0 0 0 0 200Z" fill="#fff"/>',
    "slope": '<path d="M200 60 60 200H200Z" fill="{c}"/><circle cx="160" cy="48" r="28" fill="#fff"/>',
    "corner": '<path d="M100 200V100H200V200Z" fill="{c}"/><path d="M100 100A100 100 0 0 1 200 0V100Z" fill="#fff"/>',
    "dome": '<path d="M0 200A100 100 0 0 1 200 200Z" fill="{c}"/><path d="M50 100A50 50 0 0 1 150 100Z" fill="#fff"/>',
    "ring": '<path d="M200 30A170 170 0 0 0 30 200H200Z" fill="{c}"/><path d="M200 110A90 90 0 0 0 110 200H200Z" fill="#fff"/>',
}


@dataclass(frozen=True)
class Look:
    colour: str
    shape: str

    @property
    def css(self) -> str:
        return f"block-{self.colour}"

    @property
    def svg(self) -> Markup:
        """Inline SVG, hidden from screen readers. No ids, so it can repeat on a page."""
        drawing = SHAPES[self.shape].replace("{c}", COLOURS[self.colour])
        return Markup(  # noqa: S704 - built from the constants above only
            f'<svg class="shape" viewBox="0 0 200 200" aria-hidden="true" focusable="false">{drawing}</svg>')


# Pages that aren't about one poll. Fixed, so a used link's page can't show which poll it was for.
PAGE_LOOKS = {
    "home": Look("blue", "slope"),
    "signin": Look("blue", "moons"),
    "email": Look("blue", "ring"),
    "new": Look("lilac", "corner"),
    "sent": Look("lilac", "dome"),
    "quiet": Look("lilac", "ring"),
}


def poll_look(poll_id: uuid.UUID | str) -> Look:
    """Only a UUID is accepted, so a token or an email address can't be passed by mistake."""
    if not isinstance(poll_id, uuid.UUID):
        poll_id = uuid.UUID(poll_id)
    n = int.from_bytes(hashlib.sha256(f"fairtake-look-1:{poll_id.hex}".encode()).digest()[:8], "big")
    n, colour = divmod(n, len(COLOURS))
    return Look(tuple(COLOURS)[colour], tuple(SHAPES)[n % len(SHAPES)])
