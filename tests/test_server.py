"""The MCP endpoint: credentials, protocol, search shaping, quiet logs."""

import asyncio
import hashlib
import json
import logging

import pytest
from starlette.testclient import TestClient

from web_lite_mcp import tokens as T
from web_lite_mcp.config import Settings
from web_lite_mcp.net import Page
from web_lite_mcp.server import create_app
from web_lite_mcp.tools import Tools

TOKEN = "test-token-for-unit-tests"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
HASH = hashlib.sha256(TOKEN.encode()).hexdigest()


class FakeSearch:
    """Stands in for the network when the provider is called."""

    def __init__(self, status=200, body=None):
        self.status, self.body, self.sent = status, body, []

    async def request(self, method, url, headers, content=None, **k):
        self.sent.append((method, url, headers, content))
        return Page(url, self.status, "application/json", json.dumps(self.body).encode(), False)


def client(fetcher, **k):
    s = Settings(token_hashes=(HASH,), **k)
    return TestClient(create_app(s, Tools(s, fetcher)))


def rpc(c, method, params=None, headers=AUTH, **k):
    return c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}, headers=headers, **k)


def tool(c, name, **args):
    return rpc(c, "tools/call", {"name": name, "arguments": args}).json()["result"]


@pytest.mark.parametrize("h", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": "Bearer "}, {"Authorization": f"Basic {TOKEN}"}, {"Authorization": TOKEN}, {"X-Api-Key": TOKEN}, {"Authorization": f"Bearer {HASH}"}])
def test_no_credentials_no_service(fetcher, hits, h):
    c = client(fetcher)
    for method in ("initialize", "tools/list", "tools/call"):
        r = rpc(c, method, {"name": "web_read", "arguments": {"url": "http://site.example/short"}}, headers=h)
        assert r.status_code == 401 and "Bearer" in r.headers["www-authenticate"]
    assert c.get("/mcp", headers=h).status_code == 401
    assert not hits


def test_no_token_configured_refuses_everyone(fetcher):
    s = Settings()
    assert rpc(TestClient(create_app(s, Tools(s, fetcher))), "ping").status_code == 401


def test_protocol(fetcher):
    c = client(fetcher)
    r = rpc(c, "initialize", {"protocolVersion": "2025-06-18"}).json()["result"]
    assert r["protocolVersion"] == "2025-06-18" and "tools" in r["capabilities"]
    assert c.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=AUTH).status_code == 202
    assert [t["name"] for t in rpc(c, "tools/list").json()["result"]["tools"]] == ["web_search", "web_read"]
    assert rpc(c, "nope").json()["error"]["code"] == -32601
    assert c.get("/mcp", headers=AUTH).status_code == 405
    assert c.post("/mcp", content=b"{", headers=AUTH).status_code == 400
    assert c.post("/mcp", content=b"[" * 30000, headers=AUTH).status_code == 400
    assert c.post("/mcp", content=b"x" * 40000, headers=AUTH).status_code == 413
    assert rpc(c, "ping", headers={**AUTH, "Origin": "https://evil.example"}).status_code == 403
    assert tool(c, "rm")["isError"]


def test_read_through_mcp(fetcher):
    c = client(fetcher)
    r = tool(c, "web_read", url="http://site.example/zh")
    assert not r["isError"] and set(r) == {"content", "isError"} and T.count(r["content"][0]["text"]) <= 4000
    r = tool(c, "web_read", url="http://169.254.169.254/latest/meta-data/")
    assert r["isError"] and "不允许" in r["content"][0]["text"]
    assert tool(c, "web_read")["isError"]


ROWS = [{"title": "<b>标题</b> &amp; " + "长" * 300, "url": f"https://example.com/{i}", "content": "摘要\n" * 900, "description": "<strong>摘</strong>要" * 900} for i in range(20)]


@pytest.mark.parametrize("provider,body", [("tavily", {"results": ROWS}), ("brave", {"web": {"results": ROWS}})])
def test_search_is_small(provider, body):
    f = FakeSearch(body=body)
    c = client(f, provider=provider, tavily_key="K1", brave_key="K2")
    r = tool(c, "web_search", query="雾 " * 900, max_results=50)
    text = r["content"][0]["text"]
    assert not r["isError"] and T.count(text) <= 1200 and 3 <= text.count("https://example.com/") <= 5
    assert "<" not in text and "K1" not in text and "K2" not in text
    method, url, headers, content = f.sent[0]
    assert ("K1" in headers.get("Authorization", "")) if provider == "tavily" else headers["X-Subscription-Token"] == "K2"
    assert "K1" not in url and "K2" not in url


def test_search_problems():
    assert "Key" in tool(client(FakeSearch()), "web_search", query="x")["content"][0]["text"]
    for status, body in ((401, {}), (429, {}), (500, {}), (200, []), (200, {"results": None}), (200, {"results": [1]})):
        assert tool(client(FakeSearch(status, body), tavily_key="K"), "web_search", query="x")["isError"]
    assert "没有搜到" in tool(client(FakeSearch(200, {"results": []}), tavily_key="K"), "web_search", query="x")["content"][0]["text"]
    assert tool(client(FakeSearch(), tavily_key="K"), "web_search", query=" ")["isError"]


def test_logs_hold_no_content(fetcher, caplog):
    caplog.set_level(logging.DEBUG)
    c = client(fetcher)
    for path in ("short?q=SECRETQUERY", "404?q=SECRETQUERY"):
        tool(c, "web_read", url="http://site.example/" + path)
    c2 = client(FakeSearch(body={"results": ROWS}), tavily_key="KEYKEY")
    tool(c2, "web_search", query="SECRETQUERY")
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name == "weblite")
    assert "web_read ok" in ours and "web_search ok" in ours
    for word in ("SECRETQUERY", "site.example", "雾", "KEYKEY", TOKEN):
        assert word not in ours
    assert "KEYKEY" not in repr(Settings(tavily_key="KEYKEY"))


def test_parser_process_cannot_see_the_keys(monkeypatch):
    from web_lite_mcp import extract as X

    monkeypatch.setenv("WEBLITE_TAVILY_KEY", "KEYKEY")
    seen = {}
    real = asyncio.create_subprocess_exec

    async def spy(*a, **k):
        seen.update(k["env"])
        return await real(*a, **k)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    assert asyncio.run(X.extract("你好".encode(), "text/plain"))["text"] == "你好"
    assert set(seen) == {"PYTHONPATH", "LANG", "HOME"}
