#!/usr/bin/env python3
"""Local UI server: serves the web UI and proxies browser WebSockets to realtime backends.

Browsers cannot set an Authorization header on a WebSocket, and API keys must not
reach the page, so the browser talks to /ws?endpoint=<provider>/<name>[&agent=<name>]
on this server, which opens the upstream connection with the key. With an agent
(see agents/), the server also adds the agent's prompt and tools to the session and
executes the tool calls. Backends that speak another protocol go through a bridge
(nvcf_bridge.py), which translates it into the events the page understands. Only
endpoints listed in <provider>/endpoints.json are reachable. Binds to 127.0.0.1 only.

  pip install -r ui/requirements.txt
  python ui/server.py            # then open http://127.0.0.1:8787
"""
import argparse, asyncio, json, sys
from pathlib import Path

from aiohttp import WSMsgType, web

ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).resolve().parent / "static"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import nvcf_bridge  # noqa: E402
from harness import nvcf  # noqa: E402
from harness.agents import answer_tool_calls, load_agents  # noqa: E402
from harness.realtime import (SUPPORTED_PROTOCOLS, AuthError, api_key, connect,  # noqa: E402
                              load_endpoints, load_env)


async def index(_):
    return web.FileResponse(STATIC / "index.html")


def presets_for(endpoint_id):
    """Server-side agent presets for an endpoint, from <provider>/local/presets.json."""
    return nvcf.load_presets(ROOT / endpoint_id.split("/")[0])[0]


async def list_endpoints(request):
    out = []
    for k, v in request.app["endpoints"].items():
        e = {"id": k, "description": v.get("description", ""), "has_key": bool(api_key(v)),
             "protocol": v.get("protocol"), "supported": v.get("protocol") in SUPPORTED_PROTOCOLS}
        if v.get("protocol") == nvcf.PROTOCOL:
            # The agents live on the server. The page offers the presets instead of the repo's agents.
            e["supported"] = True
            e["missing"] = nvcf.missing_settings(v)
            e["presets"] = [{"id": name, "description": p.get("description", ""), "agent": p.get("agent"),
                             "variables": p.get("variables")} for name, p in presets_for(k).items()]
        out.append(e)
    return web.json_response(out)


async def list_agents(request):
    return web.json_response([
        {"id": a.id, "description": a.description, "instructions": a.instructions,
         "greeting": a.greeting, "tools": a.describe_tools(), "local": a.local}
        for a in request.app["agents"].values()])


async def ws_proxy(request):
    eid = request.query.get("endpoint", "")
    cfg = request.app["endpoints"].get(eid)
    if not cfg:
        return web.Response(status=404, text="unknown endpoint")
    if cfg.get("protocol") == nvcf.PROTOCOL:
        return await ws_nvcf(request, eid, cfg)
    if cfg.get("protocol") not in SUPPORTED_PROTOCOLS:
        return web.Response(status=400, text="endpoint protocol not supported by this proxy")
    agent = None
    if request.query.get("agent"):
        agent = request.app["agents"].get(request.query["agent"])
        if not agent:
            return web.Response(status=404, text="unknown agent")
    runner = agent.new_session() if agent else None
    key = api_key(cfg)
    browser = web.WebSocketResponse(max_msg_size=0)
    await browser.prepare(request)
    if not key:
        await browser.send_json({"type": "error", "error": {"message": f"no API key set ({cfg['api_key_env']})"}})
        await browser.close()
        return browser

    await browser.send_json({"type": "x_proxy.connecting"})
    try:
        up = await connect(cfg, key, open_timeout=90)
    except Exception as e:  # cold start timeout, 401, DNS...
        msg = str(e) if isinstance(e, AuthError) else f"upstream connect failed: {type(e).__name__}"
        await browser.send_json({"type": "error", "error": {"message": msg}})
        await browser.close()
        return browser
    await browser.send_json({"type": "x_proxy.connected"})

    tool_tasks = set()

    async def run_tools(response_done):
        for rec in await answer_tool_calls(response_done, runner, up.send):
            await browser.send_json({"type": "x_proxy.tool_result", **rec})

    async def up_to_browser():
        greeted = False
        async for msg in up:
            msg = msg if isinstance(msg, str) else msg.decode()
            await browser.send_str(msg)
            # Once the agent's settings are applied, have it speak its greeting first.
            if agent and not greeted and '"session.updated"' in msg[:200]:
                greeted = True
                if agent.greeting and request.query.get("greeting") != "0":
                    await up.send(agent.greeting_event())
            # With an agent, this proxy is the tool executor: run the calls in a finished
            # response, return the results upstream and tell the page what happened. This runs
            # in the background so that speech keeps flowing: with a slow tool the backend
            # speaks a holding line while it waits for the result.
            if runner and '"response.done"' in msg[:200] and '"function_call"' in msg:
                task = asyncio.create_task(run_tools(json.loads(msg)))
                tool_tasks.add(task)
                task.add_done_callback(tool_tasks.discard)

    async def browser_to_up():
        async for msg in browser:
            if msg.type == WSMsgType.TEXT:
                data = msg.data
                if agent and '"session.update"' in data[:40]:  # add the agent's prompt, tools and voice
                    ev = json.loads(data)
                    agent.apply_to_session(ev.setdefault("session", {}))
                    data = json.dumps(ev)
                await up.send(data)
            elif msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                break

    tasks = [asyncio.create_task(up_to_browser()), asyncio.create_task(browser_to_up())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in [*tasks, *tool_tasks]:
            t.cancel()
        await up.close()
        await browser.close()
    return browser


async def ws_nvcf(request, eid, cfg):
    """A call to an NVCF voice agent: ?agent=<preset name>[&variables=<JSON object>]."""
    presets = presets_for(eid)
    name = request.query.get("agent", "")
    if name not in presets:
        return web.Response(status=404, text="unknown preset; add it to the provider's local/presets.json")
    variables = presets[name].get("variables")
    if request.query.get("variables"):
        try:
            variables = json.loads(request.query["variables"])
        except ValueError:
            return web.Response(status=400, text="variables is not valid JSON")
        if not isinstance(variables, dict):
            return web.Response(status=400, text="variables must be a JSON object")
    browser = web.WebSocketResponse(max_msg_size=0)
    await browser.prepare(request)
    key, missing = api_key(cfg), nvcf.missing_settings(cfg)
    if not key or missing:
        need = missing + ([] if key else [cfg["api_key_env"]])
        await browser.send_json({"type": "error", "error": {"message": "missing settings: " + ", ".join(need)}})
        await browser.close()
        return browser
    await nvcf_bridge.run(browser, cfg, key, name, presets[name], variables)
    return browser


def make_app():
    load_env()
    app = web.Application()
    app["endpoints"] = load_endpoints()
    app["agents"] = load_agents()
    app.add_routes([web.get("/", index), web.get("/api/endpoints", list_endpoints), web.get("/api/agents", list_agents), web.get("/favicon.ico", lambda _: web.Response(status=204)), web.get("/ws", ws_proxy),
                    web.static("/static", STATIC)])
    return app


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8787)
    a = ap.parse_args()
    web.run_app(make_app(), host="127.0.0.1", port=a.port)
