"""Seeds and shuffled orders (spec §3, "Seeds").

The production seed comes from a SHA-256 hash of the poll id, so it is the same
in every process. Python's built-in ``hash()`` is randomised per process and
must not be used for this.
"""

from __future__ import annotations

import hashlib
import random
from collections.abc import Sequence


def base_seed_for(poll_id: str) -> int:
    digest = hashlib.sha256(poll_id.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big")


def shuffled(items: Sequence[str], seed: int) -> list[str]:
    out = list(items)
    random.Random(seed).shuffle(out)
    return out
