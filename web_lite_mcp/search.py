"""Search providers. Only title, address and a short snippet are kept."""

from __future__ import annotations

import html
import json
import re
from urllib.parse import quote

from . import config as C
from .config import Settings
from .errors import Refused
from .net import Fetcher


def _text(s, n: int) -> str:
    s = html.unescape(re.sub(r"<[^>]{0,200}>", "", str(s or "")[:4000]))
    s = re.sub(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\ufeff\U000e0000-\U000e007f\s]+", " ", s).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


async def search(f: Fetcher, s: Settings, query: str) -> list[dict]:
    provider = s.provider or ("tavily" if s.tavily_key else "brave" if s.brave_key else "")
    key = {"tavily": s.tavily_key, "brave": s.brave_key}.get(provider, "")
    if not key:
        raise Refused("no_key", "搜索还没有配置好（服务器上缺搜索 Key）。可以直接用 web_read 读已知网址。")
    if provider == "tavily":
        body = {"query": query, "search_depth": "basic", "max_results": C.MAX_RESULTS, "include_answer": False, "include_raw_content": False}
        page = await f.request(
            "POST", "https://api.tavily.com/search",
            {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "Accept": "application/json"},
            json.dumps(body).encode(), limit=1024 * 1024, seconds=15,
        )
    else:
        page = await f.request(
            "GET", f"https://api.search.brave.com/res/v1/web/search?q={quote(query, safe='')}&count={C.MAX_RESULTS}&text_decorations=false",
            {"X-Subscription-Token": key, "Accept": "application/json"}, limit=1024 * 1024, seconds=15,
        )
    if page.status in (401, 403):
        raise Refused("search_key", "搜索 Key 被拒绝了，请告诉用户检查服务器上的 Key。")
    if page.status in (402, 429, 432, 433):
        raise Refused("search_quota", "搜索服务的额度用完了，或者请求太快。请先用已有的内容回答。")
    if page.status != 200:
        raise Refused("search_http", "搜索服务暂时出错了。")
    try:
        data = json.loads(page.body)
        rows = data["results"] if provider == "tavily" else (data.get("web") or {}).get("results", [])
        out = []
        for r in rows[: C.MAX_RESULTS]:
            url = str(r.get("url") or "")
            if url.startswith(("http://", "https://")) and len(url) <= 400 and not re.search(r"\s", url):
                out.append({"title": _text(r.get("title"), 80), "url": url, "snippet": _text(r.get("content" if provider == "tavily" else "description"), 200)})
        return out
    except (ValueError, KeyError, TypeError, AttributeError):
        raise Refused("search_format", "搜索服务返回的内容看不懂。") from None
