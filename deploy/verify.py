"""Check a running service with real MCP requests.

    python3 deploy/verify.py https://web.example.com/mcp

The token is typed in (not shown) and only ever handed to curl through a pipe.
Set WEBLITE_VERIFY_TOKEN instead for local automated runs.
"""

import getpass
import json
import os
import subprocess
import sys

url = sys.argv[1]
token = os.environ.get("WEBLITE_VERIFY_TOKEN") or getpass.getpass("粘贴令牌，然后回车（不会显示）：").strip()
bad = 0


def post(method, params=None, auth=True):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})
    cfg = ["silent", "max-time = 40", 'header = "Content-Type: application/json"', 'header = "Accept: application/json, text/event-stream"', r'write-out = "\n%{http_code}"', f"url = {json.dumps(url)}", f"data-raw = {json.dumps(body)}"]
    if auth:
        cfg.append(f'header = "Authorization: Bearer {token}"')
    out = subprocess.run(["curl", "-K", "-"], input="\n".join(cfg), capture_output=True, text=True).stdout
    text, _, code = out.rpartition("\n")
    return int(code or 0), (json.loads(text) if text.startswith("{") else {})


def check(name, ok, note=""):
    global bad
    bad += not ok
    print(("通过  " if ok else "没过  ") + name + (f"：{note}" if note else ""))


def tool(name, **args):
    r = post("tools/call", {"name": name, "arguments": args})[1].get("result", {})
    return r.get("isError", True), "".join(c.get("text", "") for c in r.get("content", []))


check("没有令牌会被拒", post("tools/list", auth=False)[0] == 401)
code, r = post("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "verify", "version": "1"}})
check("令牌有效，能连上", code == 200 and "result" in r, str(code))
check("两个工具", [t["name"] for t in post("tools/list")[1].get("result", {}).get("tools", [])] == ["web_search", "web_read"])
err, text = tool("web_read", url="https://www.gutenberg.org/files/1342/1342-h/1342-h.htm")
check("超长页面被截断", not err and "还剩" in text and len(text) <= 16000, f"{len(text)} 个字符，{text[-60:].splitlines()[-1]}")
if not err and "offset=" in text:
    n = int(text.rsplit("offset=", 1)[1])
    err, more = tool("web_read", url="https://www.gutenberg.org/files/1342/1342-h/1342-h.htm", offset=n)
    check("能翻到下一段，而且更长", not err and f"第 {n}–" in more and len(text) * 1.5 < len(more) <= 32000, f"{len(more)} 个字符")
err, text = tool("web_read", urls=["https://www.gutenberg.org/files/1342/1342-h/1342-h.htm", "https://www.gutenberg.org/files/11/11-h/11-h.htm", "http://127.0.0.1/"])
check("一次读几页，坏的一页不影响别的", not err and text.count("【外部内容结束】") == 2 and text.count("offset=") == 2 and "不允许" in text and len(text) <= 32000, f"{len(text)} 个字符")
for u in ("http://127.0.0.1/", "http://169.254.169.254/latest/meta-data/"):
    err, text = tool("web_read", url=u)
    check(f"内网地址被拒 {u}", err and "不允许" in text)
err, text = tool("web_search", query="巴黎 今日 天气")
check("搜索", not err and "http" in text, text[:60] if err else f"{len(text)} 个字符")
print("\n全部通过" if not bad else f"\n有 {bad} 项没过")
sys.exit(bool(bad))
