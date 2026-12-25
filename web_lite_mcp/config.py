"""Settings. Hard ceilings live here as constants: the environment can lower them, never raise them."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

# Ceilings (tokens are o200k_base, the encoding tiktoken maps gpt-5.x to).
MAX_READ_TOKENS = 4000  # one page, first look
MAX_NEXT_TOKENS = 8000  # reading on in the same page: fewer steps for a long article
MAX_MULTI_TOKENS = 8000  # several pages in one call, all together
MAX_PAGES = 4
MAX_SEARCH_TOKENS = 1200
MAX_RESULTS = 5
MAX_READ_CHARS = 16000

MAX_DOWNLOAD_BYTES = 3 * 1024 * 1024  # after decompression
MAX_REDIRECTS = 5
MAX_URL_CHARS = 2000
MAX_QUERY_CHARS = 300
FETCH_SECONDS = 20
EXTRACT_SECONDS = 15
MULTI_SECONDS = 40  # pages of one call that are not ready by then are reported as too slow
MAX_STORED_CHARS = 400_000  # extracted text kept in memory for paging
CACHE_PAGES = 8
CACHE_SECONDS = 20 * 60


def _int(env, name: str, default: int, top: int) -> int:
    raw = env.get(name, "").strip()
    return max(0, min(int(raw), top)) if raw else default


@dataclass
class Settings:
    token_hashes: tuple[str, ...] = ()
    provider: str = ""
    tavily_key: str = field(default="", repr=False)
    brave_key: str = field(default="", repr=False)
    state_file: Path | None = None
    deny_ips: tuple[str, ...] = ()
    contact: str = ""
    day_searches: int = 30
    day_reads: int = 30
    day_tokens: int = 80_000
    burst_calls: int = 6
    burst_seconds: int = 300

    @classmethod
    def from_env(cls, env=os.environ) -> "Settings":
        def many(name):
            return tuple(x.strip().lower() for x in env.get(name, "").split(",") if x.strip())

        state = env.get("WEBLITE_STATE_FILE", "").strip()
        s = cls(
            token_hashes=many("WEBLITE_TOKEN_SHA256"),
            provider=env.get("WEBLITE_SEARCH_PROVIDER", "").strip().lower(),
            tavily_key=env.get("WEBLITE_TAVILY_KEY", "").strip(),
            brave_key=env.get("WEBLITE_BRAVE_KEY", "").strip(),
            state_file=Path(state) if state else None,
            deny_ips=many("WEBLITE_DENY_IPS"),
            contact=env.get("WEBLITE_CONTACT", "").strip(),
            day_searches=_int(env, "WEBLITE_DAY_SEARCHES", 30, 200),
            day_reads=_int(env, "WEBLITE_DAY_READS", 30, 200),
            day_tokens=_int(env, "WEBLITE_DAY_TOKENS", 80_000, 400_000),
            burst_calls=_int(env, "WEBLITE_BURST_CALLS", 6, 30),
        )
        if any(len(h) != 64 for h in s.token_hashes):
            raise SystemExit("WEBLITE_TOKEN_SHA256 must be SHA-256 hex digests")
        if s.contact and not (s.contact.isascii() and s.contact.isprintable() and len(s.contact) <= 100):
            raise SystemExit("WEBLITE_CONTACT must be short plain text")
        if s.provider not in ("", "tavily", "brave"):
            raise SystemExit("WEBLITE_SEARCH_PROVIDER must be tavily or brave")
        return s
