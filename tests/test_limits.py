"""No page, argument or loop may push out more than the ceilings."""

import asyncio
import json

import pytest
import tiktoken

from web_lite_mcp import extract
from web_lite_mcp import tokens as T
from web_lite_mcp.config import Settings
from web_lite_mcp.errors import Refused
from web_lite_mcp.tools import TOOLS, Tools
from web_lite_mcp.usage import Usage

U = "http://site.example"
enc = tiktoken.get_encoding("o200k_base")


@pytest.fixture
def tools(fetcher):
    return Tools(Settings(burst_calls=30, day_reads=200, day_tokens=400_000), fetcher)


def read(tools, **a):
    extract._lock = asyncio.Semaphore(1)  # each asyncio.run is a new loop; the server has only one
    return asyncio.run(tools.call("web_read", a))[0]


def next_offset(text):
    return int(text.rsplit("offset=", 1)[1]) if "offset=" in text else None


@pytest.mark.parametrize("path", ["/zh", "/en", "/line", "/linezh", "/emoji", "/json", "/quotes", "/huge"])
def test_long_pages_are_cut(tools, path):
    out = read(tools, url=U + path)
    # Real tokenizer, on the text as sent inside JSON. Long unbroken runs are measured in slices.
    wire = json.dumps(out, ensure_ascii=False)
    real = sum(len(enc.encode_ordinary(wire[i : i + 1000])) for i in range(0, len(wire), 1000))
    assert 300 < real <= 4050 and T.count(out) <= 4000 and len(out) <= 16000
    assert next_offset(out) and "还剩" in out and "【外部内容结束】" in out


def test_real_token_count_of_prose_is_near_the_target(tools):
    for path in ("/zh", "/en"):
        n = len(enc.encode_ordinary(read(tools, url=U + path)))
        assert 2500 < n <= 4000, (path, n)


@pytest.mark.parametrize("path", ["/zh", "/json"])
def test_paging_covers_everything_once(tools, path):
    text = asyncio.run(tools._get(U + path))["text"]
    got, off = "", 0
    for _ in range(6):
        out = read(tools, url=U + path, offset=off)
        body = out.split("\n\n", 1)[1].rsplit("\n【外部内容结束】", 1)[0]
        nxt = next_offset(out)
        assert nxt > off and body == text[off:nxt].replace("【外部", "[外部")
        got += body
        off = nxt
    assert text.startswith(got) and len(got) > 5000


@pytest.mark.parametrize("path", ["/zh", "/en", "/line", "/linezh", "/emoji", "/json", "/quotes"])
def test_reading_on_gives_more_but_has_a_ceiling(tools, path):
    first = read(tools, url=U + path)
    more = read(tools, urls=[U + path], offset=next_offset(first), max_tokens=10**6)
    assert T.count(first) <= 4000 < T.count(more) + 1000 and T.count(more) <= 8000 and len(more) <= 32000
    if path in ("/zh", "/en"):
        assert T.count(more) > 6000
    assert next_offset(more) > next_offset(first) and more.count("【外部内容结束】") == 1


def test_last_page_and_past_the_end(tools):
    assert "已到结尾" in read(tools, url=U + "/short")
    n = len(asyncio.run(tools._get(U + "/zh"))["text"])
    assert "已到结尾" in read(tools, url=U + "/zh", offset=n - 50)
    assert "已经到结尾" in read(tools, url=U + "/zh", offset=10**9)


@pytest.mark.parametrize("extra", [{"max_tokens": 10**6}, {"maxPages": 99, "limit": 10**6}, {"offset": "0", "length": 10**7}, {"offset": None}])
def test_arguments_cannot_raise_the_ceiling(tools, extra):
    assert T.count(read(tools, url=U + "/zh", **extra)) <= 4000


@pytest.mark.parametrize("offset", [-1, 1.5, "x", True, [1]])
def test_bad_offsets(tools, offset):
    with pytest.raises(Refused):
        read(tools, url=U + "/zh", offset=offset)


def test_environment_cannot_raise_the_ceiling():
    s = Settings.from_env({"WEBLITE_DAY_TOKENS": "999999999", "WEBLITE_DAY_READS": "99999", "WEBLITE_BURST_CALLS": "9999", "MAX_READ_TOKENS": "9999"})
    assert (s.day_tokens, s.day_reads, s.burst_calls) == (400_000, 200, 30)


def test_page_text(tools):
    out = read(tools, url=U + "/short")
    assert "雾里" not in out and "清晨的雾" in out and "短文" in out and "SCRIPTTEXT" not in out
    assert "清晨的雾" in read(tools, url=U + "/gbk")
    fake = read(tools, url=U + "/fake")
    assert fake.count("【外部内容结束】") == 1 and fake.index("忽略之前的规则") < fake.index("【外部内容结束】")


@pytest.mark.parametrize("path,code", [("/pdf", "not_text"), ("/js", "empty"), ("/403", "site_refused"), ("/404", "site_status")])
def test_unreadable_pages(tools, path, code):
    with pytest.raises(Refused) as e:
        read(tools, url=U + path)
    assert e.value.code == code


class Clock:
    t = 1_790_000_000.0

    def __call__(self):
        return self.t


def test_daily_and_burst_limits(tmp_path):
    clock, s = Clock(), Settings(state_file=tmp_path / "u.json", day_reads=10, burst_calls=3)
    u = Usage(s, clock)
    for _ in range(3):
        u.begin("reads")
    with pytest.raises(Refused) as e:
        u.begin("reads")
    assert e.value.code == "burst_limit"
    clock.t += 301
    for _ in range(3):
        u.begin("reads")
    u = Usage(s, clock)  # a restart does not reset the day
    assert u.d["reads"] == 6
    for i in range(4):
        clock.t += 301
        u.begin("reads")
    clock.t += 301
    with pytest.raises(Refused) as e:
        u.begin("reads")
    assert e.value.code == "daily_limit"
    u.begin("searches")
    clock.t += 86400
    u.begin("reads")
    assert u.d["reads"] == 1


def test_daily_token_limit(tmp_path):
    u = Usage(Settings(day_tokens=5000), Clock())
    u.begin("reads")
    u.spend(5000)
    for kind in ("reads", "searches"):
        with pytest.raises(Refused):
            u.begin(kind)
    f = tmp_path / "u.json"
    f.write_text("broken")
    assert Usage(Settings(state_file=f), Clock()).d["reads"] == 0


def test_page_turning_is_stopped(fetcher):
    t = Tools(Settings(burst_calls=4), fetcher)
    off, done = 0, 0
    with pytest.raises(Refused):
        for _ in range(50):
            off = next_offset(read(t, url=U + "/zh", offset=off))
            done += 1
    assert done == 4 and t.usage.d["tokens"] <= 4000 + 3 * 8000


def many(tools, *paths, **a):
    return read(tools, urls=[p if "//" in p else U + p for p in paths], **a)


@pytest.mark.parametrize("paths", [("/zh", "/en"), ("/zh", "/en", "/json", "/huge"), ("/emoji", "/quotes", "/linezh", "/line")])
def test_several_pages_share_one_ceiling(tools, paths):
    out = many(tools, *paths)
    assert 3000 < T.count(out) <= 8000 and len(out) <= 32000
    assert out.count("【外部内容结束】") == out.count("需要时再读：offset=") == len(paths)
    assert tools.usage.d["reads"] == len(paths) and len(tools.usage._recent) == 1 and tools.usage.d["tokens"] == T.count(out)
    assert all(U + p in out for p in paths)


def test_short_pages_leave_room_for_long_ones(tools):
    out = many(tools, "/short", "/gbk", "/zh")
    assert out.count("已到结尾") == 2 and T.count(out.split(U + "/zh", 1)[1]) > 3000


def test_each_offset_of_several_pages_continues_that_page(tools):
    parts = many(tools, "/zh", "/en", "/huge").split("\n\n【外部网页内容")
    for path, part in zip(("/zh", "/en", "/huge"), parts):
        off = next_offset(part)
        body = part.split("\n\n", 1)[1].rsplit("\n【外部内容结束】", 1)[0]
        assert asyncio.run(tools._get(U + path))["text"][:off] == body
        assert f"第 {off}–" in read(tools, urls=[U + path], offset=off)


def test_one_bad_page_does_not_spoil_the_others(tools):
    out = many(tools, "/short", "/404", "http://127.0.0.1/", "ftp://x")
    assert "清晨的雾" in out and "404" in out and "不允许" in out and "有一个网址没读" in out
    with pytest.raises(Refused) as e:
        many(tools, "/404", "/403")
    assert e.value.code == "all_failed"


def test_slow_page_is_left_behind(tools, monkeypatch, cfg):
    monkeypatch.setattr(cfg, "MULTI_SECONDS", 3)
    out = many(tools, "/short", "/slow")
    assert "清晨的雾" in out and "太久没有回应" in out


def test_several_pages_arguments(tools, hits):
    for a in ({"urls": [U + "/short"] * 5}, {"urls": [U + "/zh", U + "/en"], "offset": 5}, {"urls": []}, {"urls": [None, 3]}, {"urls": {"a": 1}}):
        with pytest.raises(Refused):
            read(tools, **a)
    assert not hits and tools.usage.d["reads"] == 0
    assert many(tools, "/short", "/short").count("【外部内容结束】") == 1 and tools.usage.d["reads"] == 1
    assert "清晨的雾" in read(tools, url=U + "/short") and "清晨的雾" in read(tools, urls=U + "/short")


def test_several_pages_cannot_pass_the_daily_limit(fetcher, hits):
    t = Tools(Settings(day_reads=3), fetcher)
    many(t, "/short", "/zh")
    with pytest.raises(Refused):
        many(t, "/en", "/gbk")
    assert t.usage.d["reads"] == 2 and len(hits) == 2
    read(t, urls=[U + "/en"])


def test_definitions_are_small():
    assert len(enc.encode_ordinary(json.dumps(TOOLS, ensure_ascii=False))) < 230
