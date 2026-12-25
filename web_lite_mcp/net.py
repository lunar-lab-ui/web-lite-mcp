"""Fetching on someone else's behalf, without reaching anything private.

The address check sits in the connect step itself: the name is resolved, every
address must be public, and the connection goes to exactly the address that was
checked. Redirects are followed by hand and pass through the same step, so
neither a redirect nor a DNS answer that changes can slip past.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import ssl
import zlib
from dataclasses import dataclass
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

import certifi
import httpcore

from . import config as C
from .errors import Refused

_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_EXTRA = [
    ipaddress.ip_network(n)
    for n in ("100.64.0.0/10", "192.0.0.0/24", "192.88.99.0/24", "198.18.0.0/15", "64:ff9b:1::/48", "2001::/23", "fec0::/10", "100::/64")
]
BLOCKED = "这个地址不允许访问（只能读公网网页）。"


def is_public(addr: str, deny: tuple[str, ...] = ()) -> bool:
    try:
        ip = ipaddress.ip_address(addr.split("%")[0])
    except ValueError:
        return False
    if str(ip) in deny:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        inner = ip.ipv4_mapped or ip.sixtofour
        if ip in _NAT64 or int(ip) >> 32 == 0:
            inner = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if inner is not None:
            return is_public(str(inner), deny)
    if any(ip.version == n.version and ip in n for n in _EXTRA):
        return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local or ip.is_unspecified)


async def resolve(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    infos.sort(key=lambda i: i[0] != socket.AF_INET)
    return list(dict.fromkeys(i[4][0] for i in infos))


class GuardedBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, deny: tuple[str, ...] = ()):
        self._inner = httpcore.AnyIOBackend()
        self._deny = deny

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        try:
            addrs = await asyncio.wait_for(resolve(host, port), 5)
        except (OSError, UnicodeError, asyncio.TimeoutError):
            raise Refused("dns", "找不到这个网站，网址可能写错了。") from None
        if not addrs or not all(is_public(a, self._deny) for a in addrs):
            raise Refused("blocked_address", BLOCKED)
        last: Exception | None = None
        for a in addrs[:3]:
            try:
                return await self._inner.connect_tcp(a, port, timeout=timeout, local_address=local_address, socket_options=socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as e:
                last = e
        raise last  # type: ignore[misc]

    async def connect_unix_socket(self, *a, **k):
        raise Refused("blocked_address", BLOCKED)

    async def sleep(self, seconds):
        await self._inner.sleep(seconds)


def clean_url(url: str) -> str:
    """Normalise a web address, or refuse it."""
    bad = Refused("bad_url", "网址不对，要以 http:// 或 https:// 开头的完整网址。")
    if not isinstance(url, str):
        raise bad
    url = url.strip()
    if not url or len(url) > C.MAX_URL_CHARS or any(ord(c) < 33 or ord(c) == 127 or c == "\\" for c in url):
        raise bad
    try:
        p = urlsplit(url)
        host, port = p.hostname or "", p.port
    except ValueError:
        raise bad from None
    if p.scheme.lower() not in ("http", "https") or not host or p.username is not None or p.password is not None:
        raise bad
    default = 443 if p.scheme.lower() == "https" else 80
    if port not in (None, default):
        raise Refused("blocked_port", "只能读标准端口（80 / 443）的网页。")
    if ":" in host:
        host = f"[{host}]"
    elif re.fullmatch(r"\d+|0x[0-9a-f]*", host.rstrip(".").rsplit(".", 1)[-1], re.I):
        # Numeric hosts are read differently by different systems (0177.0.0.1, 127.1,
        # 2130706433), so only the plain dotted form is accepted.
        try:
            host = str(ipaddress.IPv4Address(host))
        except ValueError:
            raise bad from None
    else:
        try:
            host = host.encode("ascii").decode() if host.isascii() else host.encode("idna").decode()
        except UnicodeError:
            raise bad from None
    safe = "%/:=&?~+!$,;'@()*[]|"
    return urlunsplit((p.scheme.lower(), host, quote(p.path or "/", safe=safe), quote(p.query, safe=safe), ""))


@dataclass
class Page:
    url: str
    status: int
    content_type: str
    body: bytes
    cut: bool  # body stopped at the download limit


# Wikimedia only answers robots that name an operator. Sent to these sites only, and only if set.
_WIKI = re.compile(r"(^|\.)(wikipedia|wikimedia|wiktionary|wikisource|wikiquote|wikibooks|wikivoyage|wikidata|wikinews)\.org$")


class Fetcher:
    def __init__(self, deny_ips: tuple[str, ...] = (), backend: httpcore.AsyncNetworkBackend | None = None, contact: str = ""):
        self._contact = contact
        self._backend = backend or GuardedBackend(deny_ips)
        self._ssl = ssl.create_default_context(cafile=certifi.where())

    def _pool(self) -> httpcore.AsyncConnectionPool:
        return httpcore.AsyncConnectionPool(ssl_context=self._ssl, network_backend=self._backend, max_connections=2, retries=0)

    async def _once(self, method: str, url: str, headers: dict, content: bytes | None, limit: int) -> tuple[Page, str]:
        host = urlsplit(url).netloc
        base = {"Host": host, "Accept-Encoding": "gzip", "Connection": "close"}
        if self._contact and _WIKI.search(host):
            headers = {**headers, "User-Agent": f"web-lite-bot/0.1 ({self._contact}) httpcore/{httpcore.__version__}"}
        timeouts = {"connect": 8, "read": 10, "write": 8, "pool": 5}
        async with self._pool() as pool:
            async with pool.stream(method, url, headers={**base, **headers}, content=content, extensions={"timeout": timeouts}) as r:
                h = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in r.headers}
                loc = h.get("location", "") if r.status in (301, 302, 303, 307, 308) else ""
                page = Page(url, r.status, h.get("content-type", ""), b"", False)
                if loc:
                    return page, loc
                enc = h.get("content-encoding", "identity").strip().lower()
                if enc in ("gzip", "x-gzip"):
                    unzip = zlib.decompressobj(31)
                elif enc in ("", "identity"):
                    unzip = None
                else:
                    raise Refused("encoding", "这个网页的压缩格式读不了。")
                out = bytearray()
                async for chunk in r.aiter_stream():
                    # Bounded output: a small compressed file cannot blow up in memory.
                    out += unzip.decompress(chunk, limit + 1 - len(out)) if unzip else chunk
                    if len(out) > limit:
                        page.cut = True
                        break
                page.body = bytes(out[:limit])
                return page, ""

    async def request(self, method: str, url: str, headers: dict, content: bytes | None = None, *, redirects: int = 0, limit: int = C.MAX_DOWNLOAD_BYTES, seconds: float = C.FETCH_SECONDS) -> Page:
        async def go() -> Page:
            u = clean_url(url)
            for _ in range(redirects + 1):
                page, loc = await self._once(method, u, headers, content, limit)
                if not loc:
                    return page
                u = clean_url(urljoin(u, loc))
            raise Refused("redirects", "这个网址跳转太多次了。")

        try:
            return await asyncio.wait_for(go(), seconds)
        except (asyncio.TimeoutError, httpcore.TimeoutException):
            raise Refused("timeout", "网站太久没有回应。") from None
        except (httpcore.NetworkError, httpcore.ProtocolError, ssl.SSLError, zlib.error, OSError):
            raise Refused("network", "连不上这个网站。") from None

    async def page(self, url: str) -> Page:
        return await self.request(
            "GET",
            url,
            {
                "User-Agent": "Mozilla/5.0 (compatible; web-lite/0.1)",
                "Accept": "text/html,application/xhtml+xml,text/plain,application/json;q=0.9,*/*;q=0.5",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8,fr;q=0.7",
            },
            redirects=C.MAX_REDIRECTS,
        )
