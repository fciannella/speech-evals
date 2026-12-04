"""Agent definitions and client-side tool execution.

An agent is a directory under agents/ with:
  agent.json  description, instructions, optional greeting and voice, tools (OpenAI Realtime function schemas)
  tools.py    one Python function per tool, named after the tool, taking the tool's arguments
              as keyword arguments and returning a JSON-serialisable value.

A tool whose schema has an "endpoint" (an https URL) needs no Python function: its arguments
are POSTed there as a JSON body and the JSON response is the result.

Agents are read from agents/ and from agents-local/, which is git-ignored and meant for
definitions that must not be published.

On OpenAI-Realtime-style backends (Baseten) the client defines the agent in session.update
and executes the tools itself. See docs/agents-and-harnesses.md.
"""
import asyncio
import importlib.util
import json
import ssl
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

import certifi

ROOT = Path(__file__).resolve().parent.parent
AGENTS_DIR = ROOT / "agents"
LOCAL_AGENTS_DIR = ROOT / "agents-local"
SCHEMA_KEYS = ("type", "name", "description", "parameters")
HTTP_TOOL_TIMEOUT = 20
HTTP_TOOL_MAX_BYTES = 64 * 1024


def post_json(url, payload):
    """POST a JSON body and return the parsed JSON response. A JSON error body (HTTP 4xx/5xx)
    is returned as the result too, so the model sees what the service said."""
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Accept": "application/json"})
    ctx = ssl.create_default_context(cafile=certifi.where())
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TOOL_TIMEOUT, context=ctx) as r:
            body = r.read(HTTP_TOOL_MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        body = e.read(HTTP_TOOL_MAX_BYTES + 1)
    if len(body) > HTTP_TOOL_MAX_BYTES:
        raise ValueError("tool response exceeds the size limit")
    return json.loads(body)


class Agent:
    def __init__(self, path, local=False):
        self.dir = Path(path)
        self.local = local
        cfg = json.loads((self.dir / "agent.json").read_text())
        self.id = self.dir.name
        self.description = cfg.get("description", "")
        self.instructions = cfg.get("instructions", "")
        self.greeting = cfg.get("greeting", "")
        self.voice = cfg.get("voice")
        self.tools = cfg.get("tools", [])
        for t in self.tools:
            if "endpoint" in t and (urlsplit(t["endpoint"]).scheme != "https" or not urlsplit(t["endpoint"]).hostname):
                raise ValueError(f"agent {self.id}: tool {t['name']} endpoint must be an https URL")
        handlers = self._load_handlers()
        missing = [t["name"] for t in self.tools if "endpoint" not in t and t["name"] not in handlers]
        if missing:
            raise ValueError(f"agent {self.id}: no endpoint and no handler in tools.py for {', '.join(missing)}")

    @property
    def tool_schemas(self):
        """The tools as sent to the model: schema fields only, without endpoints."""
        return [{"type": "function", **{k: t[k] for k in SCHEMA_KEYS if k in t}} for t in self.tools]

    def describe_tools(self):
        """Tool schemas plus where each one runs, for display."""
        return [{**s, "remote": urlsplit(t["endpoint"]).hostname if "endpoint" in t else None}
                for s, t in zip(self.tool_schemas, self.tools)]

    def _load_handlers(self):
        """Import tools.py as a fresh module, so each session gets its own mock state."""
        p = self.dir / "tools.py"
        if not p.exists():
            return {}
        spec = importlib.util.spec_from_file_location(f"agent_tools_{self.id}_{time.monotonic_ns()}", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return {n: f for n, f in vars(mod).items() if callable(f) and not n.startswith("_")}

    def apply_to_session(self, session):
        """Merge this agent into a session.update payload. Explicit client values for
        instructions and voice win; the tool list always comes from the agent."""
        if self.instructions:
            session.setdefault("instructions", self.instructions)
        if self.tools:
            session["tools"] = self.tool_schemas
            session.setdefault("tool_choice", "auto")
        if self.voice:
            session.setdefault("audio", {}).setdefault("output", {}).setdefault("voice", self.voice)
        return session

    def greeting_event(self):
        """A response.create that makes the agent speak its greeting before the caller says anything.
        Per-response instructions do not replace the session prompt, and the spoken greeting is
        kept in the conversation history. Returns None when the agent has no greeting."""
        if not self.greeting:
            return None
        return json.dumps({"type": "response.create", "response": {
            "instructions": "Open the call by saying exactly this and nothing else: " + self.greeting,
            "tool_choice": "none"}})

    def new_session(self):
        return ToolRunner(self)


class ToolRunner:
    """Executes one session's tool calls with that session's own handler state."""

    def __init__(self, agent):
        self.agent = agent
        self.handlers = agent._load_handlers()
        self.endpoints = {t["name"]: t["endpoint"] for t in agent.tools if "endpoint" in t}
        self.allowed = {t["name"] for t in agent.tools}

    async def call(self, name, arguments):
        """Run one tool. Returns a record with the JSON output string; failures become {"error": ...}."""
        t0 = time.monotonic()
        try:
            if name not in self.allowed:
                raise ValueError(f"unknown tool {name}")
            args = json.loads(arguments or "{}")
            if not isinstance(args, dict):
                raise ValueError("tool arguments must be a JSON object")
            if name in self.endpoints:
                result, ok = await asyncio.to_thread(post_json, self.endpoints[name], args), True
            else:
                result, ok = await asyncio.to_thread(self.handlers[name], **args), True
        except Exception as e:  # bad JSON, wrong arguments, handler error: report to the model
            result, ok = {"error": f"{type(e).__name__}: {e}"}, False
        return {"name": name, "arguments": arguments, "output": json.dumps(result), "ok": ok,
                "ms": round((time.monotonic() - t0) * 1000)}


def load_agents():
    """Agents from agents/ and agents-local/. A local agent replaces a published one of the same name."""
    agents = {}
    for base, local in ((AGENTS_DIR, False), (LOCAL_AGENTS_DIR, True)):
        if base.is_dir():
            for d in sorted(base.iterdir()):
                if (d / "agent.json").exists():
                    agents[d.name] = Agent(d, local)
    return agents


async def answer_tool_calls(response_done, runner, send):
    """Given a response.done event, run every function_call in it, send each result back as a
    function_call_output item, then ask for the next response. `send` takes a JSON string.
    Returns the tool records (empty when the response had no tool calls)."""
    calls = [it for it in (response_done.get("response", {}).get("output") or [])
             if it.get("type") == "function_call"]
    records = []
    for it in calls:
        rec = await runner.call(it.get("name"), it.get("arguments"))
        rec["call_id"] = it.get("call_id")
        records.append(rec)
        await send(json.dumps({"type": "conversation.item.create", "item": {
            "type": "function_call_output", "call_id": rec["call_id"], "output": rec["output"]}}))
    if calls:
        await send(json.dumps({"type": "response.create"}))
    return records
