"""Main text of a web page.

`extract()` runs this file's `main()` in a separate short-lived process with a
time and memory limit and an empty environment, because the parser works on
untrusted input and must never see the keys the server holds.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys

from . import config as C
from .errors import Refused

TEXTUAL = re.compile(r"^(text/|application/(json|xml|xhtml\+xml|javascript|ld\+json|[\w.+-]*\+(json|xml))$)")
_lock = asyncio.Semaphore(1)


def decode(body: bytes, content_type: str, html: bool) -> str:
    names = re.findall(r"charset=[\"']?([\w-]+)", content_type, re.I)
    if html:
        names += [m.decode() for m in re.findall(rb"<meta[^>]{0,200}charset=[\"']?([\w-]+)", body[:4096], re.I)]
    for name in [*names, "utf-8", "gb18030"]:
        name = "gb18030" if name.lower() in ("gb2312", "gbk") else name
        try:
            # The body may have been cut in the middle of a character.
            return body.decode(name) if name != "utf-8" else body[: _utf8_end(body)].decode("utf-8")
        except (UnicodeDecodeError, LookupError):
            continue
    return body.decode(names[0] if names and _known(names[0]) else "utf-8", "replace")


def _known(name: str) -> bool:
    try:
        "".encode(name)
        return True
    except LookupError:
        return False


def _utf8_end(b: bytes) -> int:
    for back in range(1, 4):
        if len(b) >= back and b[-back] >= 0xC0:
            need = 2 if b[-back] < 0xE0 else 3 if b[-back] < 0xF0 else 4
            return len(b) - back if need > back else len(b)
    return len(b)


def tidy(s: str) -> str:
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    # Control, zero-width and direction-override characters carry nothing readable.
    s = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\U000e0000-\U000e007f]", "", s)
    s = re.sub(r"[ \t\u00a0\u3000]+", " ", s)
    return re.sub(r" ?\n ?", "\n", re.sub(r"\n\s*\n+", "\n\n", s)).strip()


def run(body: bytes, content_type: str) -> dict:
    kind = content_type.split(";")[0].strip().lower()
    sniff = body[:1024].lstrip().lower()
    html = kind in ("text/html", "application/xhtml+xml") or (not kind and (b"<html" in sniff or sniff.startswith(b"<!doctype html")))
    text = decode(body, content_type, html)
    if not html:
        return {"title": "", "text": tidy(text)[: C.MAX_STORED_CHARS], "total": len(tidy(text))}
    import trafilatura

    doc = trafilatura.bare_extraction(text, include_comments=False, include_tables=True, include_links=False, favor_recall=True, with_metadata=True)
    title = (getattr(doc, "title", "") or "") if doc else ""
    main = tidy((getattr(doc, "text", "") or "") if doc else "")
    if len(main) < 200:
        whole = tidy(trafilatura.html2txt(text) or "")
        main = whole if len(whole) > len(main) else main
    if not title:
        m = re.search(r"<title[^>]*>([^<]{1,300})", text, re.I)
        if m:
            import html as H

            title = H.unescape(m.group(1))
    return {"title": tidy(title).replace("\n", " ")[:120], "text": main[: C.MAX_STORED_CHARS], "total": len(main)}


async def extract(body: bytes, content_type: str) -> dict:
    kind = content_type.split(";")[0].strip().lower()
    if kind and not TEXTUAL.match(kind):
        raise Refused("not_text", "这不是文字网页（可能是 PDF、图片或文件），读不了。")
    if b"\x00" in body[:2048]:
        raise Refused("not_text", "这不是文字网页，读不了。")
    async with _lock:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "web_lite_mcp.extract", content_type[:200],
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            env={"PYTHONPATH": ":".join(p for p in sys.path if p), "LANG": "C.UTF-8", "HOME": "/nonexistent"},
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(body), C.EXTRACT_SECONDS)
        except asyncio.TimeoutError:
            raise Refused("extract_timeout", "这个网页太复杂，没能整理出正文。") from None
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
    try:
        return json.loads(out)
    except ValueError:
        raise Refused("extract", "没能整理出这个网页的正文。") from None


def main() -> None:
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (C.EXTRACT_SECONDS, C.EXTRACT_SECONDS))
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (800 * 1024 * 1024,) * 2)
    result = run(sys.stdin.buffer.read(), sys.argv[1] if len(sys.argv) > 1 else "")
    sys.stdout.buffer.write(json.dumps(result).encode())


if __name__ == "__main__":
    main()
