#!/usr/bin/env python3
"""Local UI server: serves the web UI and proxies browser WebSockets to realtime backends.

Browsers cannot set an Authorization header on a WebSocket, and API keys must not
reach the page, so the browser talks to /ws?endpoint=<provider>/<name> on this
server, which opens the upstream connection with the key. Only endpoints listed in
<provider>/endpoints.json are reachable. Binds to 127.0.0.1 only.

  pip install -r ui/requirements.txt
  python ui/server.py            # then open http://127.0.0.1:8787
"""
import argparse, asyncio, json, os, ssl
from pathlib import Path

import certifi, websockets
from aiohttp import WSMsgType, web

ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).resolve().parent / "static"


def load_env():
    """Load ROOT/.env. KEY=VALUE lines are supported; a single bare value is taken as BASETEN_API_KEY."""
    p = ROOT / ".env"
    if not p.exists():
        return
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            if v.strip():
                os.environ.setdefault(k.strip().removeprefix("export "), v.strip().strip("'\""))
        else:
            os.environ.setdefault("BASETEN_API_KEY", line)


def load_endpoints():
    eps = {}
    for f in sorted(ROOT.glob("*/endpoints.json")):
        for name, cfg in json.loads(f.read_text()).items():
            eps[f"{f.parent.name}/{name}"] = cfg
    return eps


def api_key(cfg):
    return os.environ.get(cfg["api_key_env"]) or os.environ.get("BASETEN_API_KEY")


async def index(_):
    return web.FileResponse(STATIC / "index.html")


async def list_endpoints(request):
    eps = request.app["endpoints"]
    return web.json_response([
        {"id": k, "description": v.get("description", ""), "has_key": bool(api_key(v))}
        for k, v in eps.items()])


async def ws_proxy(request):
    eid = request.query.get("endpoint", "")
    cfg = request.app["endpoints"].get(eid)
    if not cfg:
        return web.Response(status=404, text="unknown endpoint")
    key = api_key(cfg)
    browser = web.WebSocketResponse(max_msg_size=0)
    await browser.prepare(request)
    if not key:
        await browser.send_json({"type": "error", "error": {"message": f"no API key set ({cfg['api_key_env']})"}})
        await browser.close()
        return browser

    ctx = ssl.create_default_context(cafile=certifi.where())
    await browser.send_json({"type": "x_proxy.connecting"})
    try:
        up = await websockets.connect(cfg["url"], additional_headers={"Authorization": f"Api-Key {key}"},
                                      ssl=ctx, open_timeout=90, max_size=None)
    except Exception as e:  # cold start timeout, 401, DNS...
        status = getattr(getattr(e, "response", None), "status_code", None)
        await browser.send_json({"type": "error", "error": {"message": f"upstream connect failed: {type(e).__name__} {status or ''}".strip(),
                                                             "cold_start_hint": status is None}})
        await browser.close()
        return browser
    await browser.send_json({"type": "x_proxy.connected"})

    async def up_to_browser():
        async for msg in up:
            await browser.send_str(msg if isinstance(msg, str) else msg.decode())

    async def browser_to_up():
        async for msg in browser:
            if msg.type == WSMsgType.TEXT:
                await up.send(msg.data)
            elif msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                break

    tasks = [asyncio.create_task(up_to_browser()), asyncio.create_task(browser_to_up())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        await up.close()
        await browser.close()
    return browser


def make_app():
    load_env()
    app = web.Application()
    app["endpoints"] = load_endpoints()
    app.add_routes([web.get("/", index), web.get("/api/endpoints", list_endpoints), web.get("/favicon.ico", lambda _: web.Response(status=204)), web.get("/ws", ws_proxy),
                    web.static("/static", STATIC)])
    return app


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8787)
    a = ap.parse_args()
    web.run_app(make_app(), host="127.0.0.1", port=a.port)
