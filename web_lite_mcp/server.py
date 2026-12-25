"""A small stateless MCP server (Streamable HTTP, plain JSON answers).

Logs hold the tool name, outcome, size and time. Never the query, the address,
the page or the token.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import __version__
from .config import Settings
from .errors import Refused
from .tools import TOOLS, Tools

log = logging.getLogger("weblite")
PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MAX_BODY = 32 * 1024


def _err(id_, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}


def create_app(s: Settings, tools: Tools | None = None) -> Starlette:
    tools = tools or Tools(s)

    def allowed(request: Request) -> bool:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        digest = hashlib.sha256(token.strip().encode()).hexdigest()
        ok = False
        for h in s.token_hashes:
            ok |= hmac.compare_digest(h, digest)
        return ok and scheme.lower() == "bearer"

    async def call_tool(params: dict) -> dict:
        name, args = params.get("name"), params.get("arguments")
        known = name if name in ("web_search", "web_read") else "unknown"
        t = time.monotonic()
        try:
            text, n = await tools.call(name, args if isinstance(args, dict) else {})
            log.info("%s ok tokens=%d ms=%d", known, n, (time.monotonic() - t) * 1000)
            return {"content": [{"type": "text", "text": text}], "isError": False}
        except Refused as e:
            log.info("%s %s ms=%d", known, e.code, (time.monotonic() - t) * 1000)
            return {"content": [{"type": "text", "text": e.message}], "isError": True}
        except Exception as e:  # the message could contain an address, so only the type is logged
            log.error("%s failed %s", known, type(e).__name__)
            return {"content": [{"type": "text", "text": "联网服务内部出错了。"}], "isError": True}

    async def one(msg) -> dict | None:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            return _err(None, -32600, "Invalid Request")
        id_, method = msg.get("id"), msg["method"]
        params = msg["params"] if isinstance(msg.get("params"), dict) else {}
        if "id" not in msg:
            return None
        if method == "initialize":
            want = params.get("protocolVersion")
            res = {
                "protocolVersion": want if want in PROTOCOLS else PROTOCOLS[0],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "web-lite-mcp", "version": __version__},
            }
        elif method == "ping":
            res = {}
        elif method == "tools/list":
            res = {"tools": TOOLS}
        elif method == "tools/call":
            res = await call_tool(params)
        else:
            return _err(id_, -32601, "Method not found")
        return {"jsonrpc": "2.0", "id": id_, "result": res}

    async def mcp(request: Request) -> Response:
        if not allowed(request):
            return JSONResponse(_err(None, -32001, "Unauthorized"), status_code=401, headers={"WWW-Authenticate": 'Bearer realm="web-lite-mcp"'})
        if request.method != "POST":
            return Response(status_code=405, headers={"Allow": "POST"})
        if request.headers.get("origin"):
            return JSONResponse(_err(None, -32600, "Origin not allowed"), status_code=403)
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_BODY:
                return JSONResponse(_err(None, -32600, "Request too large"), status_code=413)
        try:
            msg = json.loads(bytes(body))
        except (ValueError, RecursionError):
            return JSONResponse(_err(None, -32700, "Parse error"), status_code=400)
        if isinstance(msg, list):
            out = [r for r in [await one(m) for m in msg[:5]] if r is not None]
            return JSONResponse(out) if out else Response(status_code=202)
        r = await one(msg)
        return JSONResponse(r) if r is not None else Response(status_code=202)

    async def health(_: Request) -> Response:
        return JSONResponse({"ok": True})

    return Starlette(routes=[Route("/mcp", mcp, methods=["GET", "POST", "DELETE"]), Route("/health", health)])
