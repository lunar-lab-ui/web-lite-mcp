"""Daily and short-term limits, so a loop of page turns cannot run up a bill."""

from __future__ import annotations

import json
import logging
import os
import time
from collections import deque
from datetime import datetime
from zoneinfo import ZoneInfo

from .config import Settings
from .errors import Refused

log = logging.getLogger("weblite")
PARIS = ZoneInfo("Europe/Paris")


class Usage:
    def __init__(self, s: Settings, now=time.time):
        self.s, self._now = s, now
        self._recent: deque[float] = deque()
        self.d = {"day": "", "searches": 0, "reads": 0, "tokens": 0}
        if s.state_file and s.state_file.exists():
            try:
                raw = json.loads(s.state_file.read_text())
                self.d = {"day": str(raw["day"]), **{k: int(raw[k]) for k in ("searches", "reads", "tokens")}}
            except (OSError, ValueError, KeyError, TypeError):
                log.warning("usage file unreadable, starting from zero")
        self._roll()

    def _roll(self) -> None:
        day = datetime.fromtimestamp(self._now(), PARIS).date().isoformat()
        if self.d["day"] != day:
            self.d = {"day": day, "searches": 0, "reads": 0, "tokens": 0}

    def _save(self) -> None:
        f = self.s.state_file
        if not f:
            return
        try:
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.d))
            os.replace(tmp, f)
        except OSError:
            log.error("usage file not writable")

    def begin(self, kind: str, n: int = 1) -> None:
        """Count one call of n pages, or refuse it. kind: searches | reads."""
        self._roll()
        now = self._now()
        while self._recent and now - self._recent[0] > self.s.burst_seconds:
            self._recent.popleft()
        if self.d[kind] + n > getattr(self.s, f"day_{kind}") or self.d["tokens"] >= self.s.day_tokens:
            raise Refused("daily_limit", "今天的联网额度用完了，巴黎时间零点恢复。请用已有的内容回答，不要再试。")
        if len(self._recent) >= self.s.burst_calls:
            wait = int((self.s.burst_seconds - (now - self._recent[0])) // 60) + 1
            raise Refused("burst_limit", f"短时间内查得太多了，约 {wait} 分钟后再用。请先用已经读到的内容回答。")
        self._recent.append(now)
        self.d[kind] += n
        self._save()

    def spend(self, tokens: int) -> None:
        self._roll()
        self.d["tokens"] += tokens
        self._save()
