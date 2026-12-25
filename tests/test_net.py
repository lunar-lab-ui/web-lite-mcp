"""Private addresses must be refused however they are written or reached."""

import asyncio

import pytest

from web_lite_mcp import net
from web_lite_mcp.errors import Refused


def run(c):
    return asyncio.run(c)


def refused(coro):
    with pytest.raises(Refused) as e:
        run(coro)
    return e.value.code


PRIVATE = [
    "http://127.0.0.1/", "http://127.1/", "http://2130706433/", "http://0x7f000001/", "http://0177.0.0.1/", "http://0.0.0.0/",
    "http://localhost/", "http://localhost./", "http://10.0.0.5/", "http://172.16.3.4/", "http://192.168.1.1/", "http://100.64.0.1/",
    "http://169.254.169.254/latest/meta-data/", "http://[::1]/", "http://[::]/", "http://[fe80::1]/", "http://[fd00::1]/",
    "http://[fd00:ec2::254]/", "http://[::ffff:127.0.0.1]/", "http://[::ffff:a9fe:a9fe]/", "http://[64:ff9b::7f00:1]/",
    "http://[2002:7f00:1::]/", "http://[::127.0.0.1]/", "http://224.0.0.1/", "http://255.255.255.255/", "http://198.18.0.1/", "http://203.0.113.7/",
    "https://127.0.0.1/",
]


@pytest.mark.parametrize("url", PRIVATE)
def test_private_addresses(fetcher, url):
    assert refused(fetcher.page(url)) in ("blocked_address", "bad_url")


@pytest.mark.parametrize("url", [u for u in PRIVATE if u.startswith("http://")])
def test_redirect_to_private(fetcher, hits, url):
    assert refused(fetcher.page("http://site.example/to?u=" + url)) in ("blocked_address", "bad_url")
    assert len(hits) == 1


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.com/", "gopher://example.com/", "http://u:p@example.com/", "http://example.com\\@127.0.0.1/", "//example.com", "example.com", "http://", "http://exa mple.com/", "http://a\r\nHost: x/", "http://[::1", "x" * 3000, "", None, 5])
def test_bad_urls(fetcher, url):
    assert refused(fetcher.page(url)) == "bad_url"


@pytest.mark.parametrize("url", ["http://example.com:22/", "http://example.com:8790/", "https://example.com:80/"])
def test_other_ports(fetcher, url):
    assert refused(fetcher.page(url)) == "blocked_port"


@pytest.mark.parametrize("to", ["file:///etc/passwd", "http://example.com:22/", "ftp://example.com/"])
def test_redirect_to_bad_scheme_or_port(fetcher, to):
    assert refused(fetcher.page("http://site.example/to?u=" + to)) in ("bad_url", "blocked_port")


@pytest.mark.parametrize("answers", [["10.0.0.1"], ["93.184.216.34", "127.0.0.1"], ["::ffff:10.0.0.1"], []])
def test_name_that_resolves_to_private(monkeypatch, answers):
    async def fake(host, port):
        return answers

    monkeypatch.setattr(net, "resolve", fake)
    assert refused(net.Fetcher().page("http://innocent.example/")) == "blocked_address"


def test_connects_to_the_address_it_checked(monkeypatch):
    """A name that turns private on the second lookup gains nothing: there is only one lookup."""
    calls, dialled = [], []

    async def fake(host, port):
        calls.append(host)
        return ["93.184.216.34"] if len(calls) == 1 else ["127.0.0.1"]

    class Inner:
        async def connect_tcp(self, host, port, **k):
            dialled.append(host)
            raise net.httpcore.ConnectError("test")

    monkeypatch.setattr(net, "resolve", fake)
    b = net.GuardedBackend()
    b._inner = Inner()
    assert refused(net.Fetcher(backend=b).page("http://rebind.example/")) == "network"
    assert (calls, dialled) == (["rebind.example"], ["93.184.216.34"])


def test_public_check():
    for a in ("93.184.216.34", "2606:4700::1111", "::ffff:93.184.216.34"):
        assert net.is_public(a)
    assert not net.is_public("93.184.216.34", ("93.184.216.34",))
    assert not net.is_public("::ffff:93.184.216.34", ("93.184.216.34",))
    assert not net.is_public("nonsense")


def test_redirect_loop(fetcher, hits):
    assert refused(fetcher.page("http://site.example/loop")) == "redirects"
    assert len(hits) == 6


def test_normal_redirect(fetcher):
    p = run(fetcher.page("http://site.example/to?u=/short"))
    assert p.status == 200 and p.url == "http://site.example/short"


def test_download_and_unpack_limits(fetcher, cfg):
    p = run(fetcher.page("http://site.example/huge"))
    assert p.cut and len(p.body) == cfg.MAX_DOWNLOAD_BYTES
    p = run(fetcher.page("http://site.example/bomb"))
    assert p.cut and len(p.body) == cfg.MAX_DOWNLOAD_BYTES


def test_drip_feed_times_out(fetcher):
    assert refused(fetcher.request("GET", "http://site.example/slow", {}, seconds=1)) == "timeout"


def test_contact_goes_to_wikimedia_only(site, hits):
    from conftest import TestBackend

    class B(TestBackend):
        async def connect_tcp(self, host, port, **k):
            return await super().connect_tcp("site.example", port, **k)

    for contact in ("", "https://contact.example/"):
        hits.clear()
        f = net.Fetcher(backend=B(site), contact=contact)
        run(f.page("http://en.wikipedia.org/to?u=http://notwikipedia.org/short"))
        first, second = (h["User-Agent"] for _, h in hits)
        assert ("contact.example" in first) == bool(contact) and "contact.example" not in second
