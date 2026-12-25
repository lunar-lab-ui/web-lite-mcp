"""Token counting that stays fast and safe on hostile text.

tiktoken can take very long on huge runs without spaces, so nothing longer than
STEP characters is ever encoded at once. Each piece is counted both as is and as
it looks inside JSON (quotes and line breaks escaped); the larger number counts.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

# tiktoken downloads its vocabulary here once (and checks its hash), then works offline.
os.environ.setdefault("TIKTOKEN_CACHE_DIR", str(Path(__file__).parent / "data"))

import tiktoken  # noqa: E402

STEP = 200
_enc = tiktoken.get_encoding("o200k_base")


def _piece(s: str) -> int:
    esc = json.dumps(s, ensure_ascii=False)[1:-1]
    n = len(_enc.encode_ordinary(s))
    return n if esc == s else max(n, len(_enc.encode_ordinary(esc)))


def count(s: str) -> int:
    return sum(_piece(s[i : i + STEP]) for i in range(0, len(s), STEP))


def fit(s: str, budget: int, max_chars: int) -> int:
    """Largest prefix length of s within budget tokens and max_chars characters."""
    end, used, limit = 0, 0, min(len(s), max_chars)
    while end < limit:
        piece = s[end : min(end + STEP, limit)]
        n = _piece(piece)
        if used + n > budget:
            lo, hi = 0, len(piece)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if used + _piece(piece[:mid]) <= budget:
                    lo = mid
                else:
                    hi = mid - 1
            return end + lo
        used += n
        end += len(piece)
    return end


def nice_cut(s: str, end: int) -> int:
    """Move a cut back to a line or sentence end if one is close (last 10%)."""
    if end >= len(s):
        return len(s)
    floor = int(end * 0.9)
    for marks in ("\n", "。！？!?", ".；; "):
        at = max(s.rfind(m, floor, end) for m in marks)
        if at > 0:
            return at + 1
    return end
