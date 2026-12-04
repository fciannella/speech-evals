#!/usr/bin/env python3
"""Place a test call to the NVCF voice agent.

Connects, selects an agent preset, records the greeting, then plays each turn into the
call as caller audio and records what the agent says and does. The deployment takes
audio only, so a turn is a WAV file, or text that macOS `say` turns into speech.

  .venv/bin/python nvcf/scripts/smoke_test.py --list
  .venv/bin/python nvcf/scripts/smoke_test.py --preset finance --greeting-only
  .venv/bin/python nvcf/scripts/smoke_test.py --preset finance "I lost my debit card." caller2.wav

Each replica takes one call at a time, so every run holds a slot until it ends.
Results go to results/<time>-nvcf-<endpoint>-<preset>/ (git-ignored).
"""
import argparse
import asyncio
import collections
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import websockets

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from harness import nvcf  # noqa: E402
from harness.realtime import AuthError, api_key, load_endpoints, load_env  # noqa: E402

PRESET_FILES = [ROOT / "nvcf/local/presets.json", ROOT / "nvcf/presets.example.json"]
DEFAULT_TURN = ROOT / "baseten/assets/baseten_test_prompt.wav"
SILENCE = bytes(nvcf.FRAME_BYTES)


def load_presets():
    for f in PRESET_FILES:
        if f.exists():
            return json.loads(f.read_text()), f
    return {}, None


def synthesize(text, folder):
    """Turn text into a 16 kHz caller recording with the macOS `say` command."""
    if not shutil.which("say"):
        sys.exit("Text turns need the macOS `say` command. Pass WAV files instead.")
    out = Path(folder) / f"say-{abs(hash(text)) % 10**8}.wav"
    subprocess.run(["say", "-o", str(out), "--file-format=WAVE", "--data-format=LEI16@16000", text], check=True)
    return out


class Call:
    """One live call: a paced microphone feed going out, frames coming back on a queue."""

    def __init__(self, ws, trace=None):
        self.ws, self.trace = ws, trace
        self.t0 = time.monotonic()
        self.outgoing = collections.deque()
        self.turn_sent = asyncio.Event()
        self.turn_end = None
        self.inbox = asyncio.Queue()
        self.close_code = self.close_reason = None
        self.out_rate = None

    def now(self):
        return time.monotonic() - self.t0

    async def microphone(self):
        """Send one 20 ms frame every 20 ms: the queued turn if there is one, silence otherwise."""
        due = time.monotonic()
        try:
            while True:
                speech = bool(self.outgoing)
                await self.ws.send(nvcf.audio_frame(self.outgoing.popleft() if speech else SILENCE))
                if speech and not self.outgoing:
                    self.turn_end = time.monotonic()
                    self.turn_sent.set()
                due += 0.02
                await asyncio.sleep(max(0, due - time.monotonic()))
        except websockets.exceptions.ConnectionClosed:
            pass

    async def receiver(self):
        try:
            async for raw in self.ws:
                if not isinstance(raw, (bytes, bytearray)):
                    continue
                kind, value = nvcf.decode(raw)
                if kind:
                    await self.inbox.put((kind, value, time.monotonic()))
        except websockets.exceptions.ConnectionClosed:
            pass
        self.close_code, self.close_reason = self.ws.close_code, self.ws.close_reason
        await self.inbox.put(("closed", self.close_code, time.monotonic()))

    def say(self, pcm):
        self.turn_sent.clear()
        self.turn_end = None
        self.outgoing.extend(nvcf.chunks(pcm))

    async def listen(self, timeout, quiet, wait_for_turn=False, log=print):
        """Collect what the agent does until it has finished speaking and nothing is pending."""
        rec = {"audio": bytearray(), "user_text": None, "heard_s": None, "agent_text": [], "spoken": [], "tools": [],
               "routing": [], "delegations": [], "llm": [], "errors": [], "first_audio_s": None,
               "answer_audio_s": None, "done_s": None, "closed": False, "timed_out": False}
        open_work = set()
        speaking = spoke = routed = False
        burst = 0
        started = last = time.monotonic()
        while True:
            try:
                kind, value, at = await asyncio.wait_for(self.inbox.get(), 0.2)
            except asyncio.TimeoutError:
                idle = time.monotonic() - last
                sent = self.turn_sent.is_set() or not wait_for_turn
                settled = sent and not speaking and not open_work
                if settled and ((spoke and idle >= quiet) or (routed and idle >= 3 * quiet)):
                    break
                if time.monotonic() - started > timeout:
                    rec["timed_out"] = True
                    break
                continue
            ref = self.turn_end if (wait_for_turn and self.turn_end) else started
            rel = round(at - ref, 2)
            if kind == "closed":
                rec["closed"] = True
                break
            if kind == "audio":
                self.out_rate = value["sample_rate"] or self.out_rate
                if wait_for_turn and not self.turn_sent.is_set():
                    continue  # tail of earlier speech; not part of this turn
                if rec["first_audio_s"] is None and any(value["pcm"]):
                    rec["first_audio_s"] = rel
                rec["audio"] += value["pcm"]
                burst += len(value["pcm"])
                spoke, last = True, at
                continue
            ev = value
            etype, data = ev.get("type"), ev.get("data") or {}
            if self.trace:
                self.trace.write(json.dumps({"t": round(at - self.t0, 3), **ev}, ensure_ascii=False) + "\n")
            if etype == "bot-started-speaking":
                speaking, last = True, at
            elif etype == "bot-stopped-speaking":
                speaking, last = False, at
                rec["done_s"] = rel
                if self.trace and self.out_rate:
                    self.trace.write(json.dumps({"t": round(at - self.t0, 3), "type": "x-audio-received",
                                                 "seconds": round(burst / 2 / self.out_rate, 2)}) + "\n")
                burst = 0
            elif etype == "user-llm-text":
                rec["user_text"] = ((rec["user_text"] or "") + " " + data.get("text", "")).strip()
                rec["heard_s"] = rel
                log(f"  [{rel:6.2f}s] heard: {data.get('text', '')}")
            elif etype == "bot-transcription":
                # Text as generated. Anything said while backend work is still open is a progress line.
                rec["agent_text"].append({"text": data.get("text", "").strip(), "generated_s": rel,
                                          "spoken_s": None, "kind": "progress" if open_work else "answer"})
                last = at
            elif etype == "bot-output" and data.get("spoken_status") == "new":
                # A sentence starts playing. It belongs to the newest generated text that contains it.
                text = data.get("text", "").strip()
                source = next((x for x in reversed(rec["agent_text"]) if text and text in x["text"]), None)
                kind3 = source["kind"] if source else ("answer" if wait_for_turn else "greeting")
                if source is None:
                    source = {"text": text, "generated_s": None, "spoken_s": None, "kind": kind3}
                    rec["agent_text"].append(source)
                if source["spoken_s"] is None:
                    source["spoken_s"] = rel
                if kind3 == "answer" and rec["answer_audio_s"] is None:
                    rec["answer_audio_s"] = rel
                rec["spoken"].append({"t": rel, "kind": kind3, "text": text})
                log(f"  [{rel:6.2f}s] agent says ({kind3}): {text}")
                last = at
            elif etype == "server-message":
                kind2 = data.get("type", "")
                if kind2 == "agent.routing":
                    routed = True
                    rec["routing"].append({"t": rel, "action": data.get("action")})
                    log(f"  [{rel:6.2f}s] routing: {data.get('action')}")
                elif kind2 == "agent.delegation":
                    state, did = data.get("state"), data.get("delegation_id")
                    (open_work.add if state == "started" else open_work.discard)(did)
                    rec["delegations"].append({"t": rel, "state": state})
                    if state != "started":
                        log(f"  [{rel:6.2f}s] backend work {state}")
                    last = at
                elif kind2 == "llm.generation":
                    rec["llm"].append({"t": rel, **{k: data.get(k) for k in (
                        "agent_role", "purpose", "tool_round", "input_tokens", "output_tokens", "finish_reason")
                        if data.get(k) is not None}})
                elif kind2 in ("tool.call", "tool.result", "tool.error", "tool.cancelled"):
                    item = {"t": rel, "event": kind2, **{k: v for k, v in data.items() if k != "type"}}
                    rec["tools"].append(item)
                    detail = data.get("arguments") if kind2 == "tool.call" else data.get("result", data.get("error"))
                    log(f"  [{rel:6.2f}s] {kind2} {data.get('name', '')}: {json.dumps(detail, ensure_ascii=False)[:300]}")
                    last = at
                elif kind2.endswith("error"):
                    rec["errors"].append({"t": rel, **data})
                    log(f"  [{rel:6.2f}s] {kind2}: {json.dumps(data, ensure_ascii=False)[:300]}")
                    if kind2 == "session.error":
                        break
        return rec


def finish(rec, out_dir, name, rate):
    """Save a phase's audio and turn the record into plain JSON."""
    audio = rec.pop("audio")
    rec["audio_seconds"] = round(len(audio) / 2 / rate, 2) if rate else 0
    rec["silent"] = not any(audio)
    if audio and rate:
        nvcf.save_wav(out_dir / f"{name}.wav", audio, rate)
        rec["audio_file"] = f"{name}.wav"
    return rec


async def run(a, cfg, key, agent, variables, turns, out_dir):
    log = print
    t_connect = time.monotonic()
    ws = await nvcf.connect(cfg, key, max_wait=a.max_wait, log=log)
    log(f"connected in {time.monotonic() - t_connect:.2f}s (HTTP {ws.response.status_code})")
    trace = open(out_dir / "events.jsonl", "w") if a.trace else None
    result = {"endpoint": a.endpoint, "preset": a.preset, "agent": agent, "started": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    try:
        t_cfg = time.monotonic()
        ready, handshake = await nvcf.configure(ws, agent, variables)
        result["ready_s"] = round(time.monotonic() - t_cfg, 2)
        result["session_ready"] = ready
        (out_dir / "session-ready.json").write_text(json.dumps(ready, indent=2) + "\n")
        caps = next((e["data"] for e in handshake if (e.get("data") or {}).get("type") == "session.capabilities"), None)
        if caps:
            (out_dir / "session-capabilities.json").write_text(json.dumps(caps, indent=2) + "\n")
        if trace:
            for ev in handshake:
                trace.write(json.dumps({"t": 0, **ev}, ensure_ascii=False) + "\n")
        pipe, models = ready.get("pipeline") or {}, ready.get("models") or {}
        log(f"session ready in {result['ready_s']}s: agent={ready.get('agent')} ({ready.get('agent_label', '')}), "
            f"revision={ready.get('service_revision')}, pipeline={pipe.get('mode', 'single')}, voice={ready.get('voice')}")
        log("  models: " + ", ".join(f"{k}={v.get('id')}" for k, v in models.items() if isinstance(v, dict)))
        log(f"  tools: {len(ready.get('tools') or [])}; limits: session {ready.get('session_timeout_seconds')}s, "
            f"idle {ready.get('idle_timeout_seconds')}s, reply {ready.get('reply_max_tokens')} tokens")

        call = Call(ws, trace)
        tasks = [asyncio.ensure_future(call.receiver()), asyncio.ensure_future(call.microphone())]
        try:
            if ready.get("first_message"):
                log("greeting:")
                g = await call.listen(a.turn_timeout, quiet=1.0, log=log)
                result["greeting"] = finish(g, out_dir, "greeting", call.out_rate)
                log(f"  first audio {g['first_audio_s']}s after ready; {g['audio_seconds']}s of audio")
                if g["closed"]:
                    log("  the server closed the call during the greeting")
            result["turns"] = []
            for i, (label, pcm) in enumerate(turns, 1):
                if result.get("greeting", {}).get("closed") or (result["turns"] and result["turns"][-1]["closed"]):
                    log("call already closed; skipping remaining turns")
                    break
                log(f"turn {i}: {label} ({len(pcm) / 2 / nvcf.IN_RATE:.1f}s of caller audio)")
                call.say(pcm)
                t = await call.listen(a.turn_timeout + len(pcm) / 2 / nvcf.IN_RATE, quiet=a.quiet, wait_for_turn=True, log=log)
                t = finish(t, out_dir, f"turn-{i}", call.out_rate)
                t["input"] = label
                result["turns"].append(t)
                note = " (timed out)" if t["timed_out"] else " (the server closed the call)" if t["closed"] else ""
                log(f"  after the caller audio ended: heard {t['heard_s']}s, first audio {t['first_audio_s']}s, "
                    f"answer audio {t['answer_audio_s']}s, finished {t['done_s']}s; "
                    f"{t['audio_seconds']}s of agent audio{note}")
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        await ws.close()
        if trace:
            trace.close()
    result["closed_by_server"] = any(p["closed"] for p in [result.get("greeting", {"closed": False})] + result.get("turns", []))
    if result["closed_by_server"]:
        result["close_code"], result["close_reason"] = call.close_code, call.close_reason
        log(f"the server closed the call: code {call.close_code} {call.close_reason or ''}".rstrip())
    (out_dir / "run.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    log(f"saved to {out_dir.relative_to(ROOT)}/")
    phases = ([result["greeting"]] if "greeting" in result else []) + result["turns"]
    return all(not p["silent"] and not p["timed_out"] and not p["errors"] for p in phases) and bool(phases)


def main():
    load_env()
    endpoints = {k: v for k, v in load_endpoints().items() if v.get("protocol") == nvcf.PROTOCOL}
    presets, preset_file = load_presets()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("turns", nargs="*", help="caller turns: WAV files, or text spoken with macOS `say`")
    ap.add_argument("--endpoint", default=next(iter(endpoints), None), choices=list(endpoints))
    ap.add_argument("--preset", help="entry in nvcf/local/presets.json (default: the first one)")
    ap.add_argument("--agent", help="agent id to select, instead of a preset")
    ap.add_argument("--variables-file", type=Path, help="JSON file of per-call variables, with --agent")
    ap.add_argument("--greeting-only", action="store_true", help="hang up after the greeting")
    ap.add_argument("--list", action="store_true", help="show endpoints and presets, then exit")
    ap.add_argument("--trace", action="store_true", help="also write every event to events.jsonl")
    ap.add_argument("--max-wait", type=float, default=60, help="seconds to wait for a free replica")
    ap.add_argument("--turn-timeout", type=float, default=120, help="seconds to wait for the agent per turn")
    ap.add_argument("--quiet", type=float, default=2.0, help="seconds of silence that end a turn")
    ap.add_argument("--output-dir", type=Path)
    a = ap.parse_args()

    if a.list:
        for name, cfg in endpoints.items():
            need = nvcf.missing_settings(cfg) + ([] if api_key(cfg) else [cfg["api_key_env"]])
            print(f"endpoint {name}: {cfg.get('description', '')}" + (f"  [missing: {', '.join(need)}]" if need else ""))
        print(f"presets ({preset_file.relative_to(ROOT) if preset_file else 'none'}):")
        for name, p in presets.items():
            print(f"  {name}: agent={p.get('agent')} variables={sorted(p.get('variables') or {})}  {p.get('description', '')}")
        return
    if not a.endpoint:
        sys.exit("No pipecat-protobuf endpoint found in */endpoints.json")
    cfg = endpoints[a.endpoint]
    need = nvcf.missing_settings(cfg)
    key = api_key(cfg)
    if need or not key:
        sys.exit("Missing settings in the environment or .env: "
                 + ", ".join(need + ([] if key else [f"{cfg['api_key_env']} (or {cfg['api_key_env']}_FILE)"])))

    if a.agent:
        agent = a.agent
        variables = json.loads(a.variables_file.read_text()) if a.variables_file else None
        a.preset = a.preset or a.agent
    else:
        if preset_file is None or preset_file.name != "presets.json":
            sys.exit("Create nvcf/local/presets.json (see nvcf/presets.example.json), or pass --agent.")
        a.preset = a.preset or next(iter(presets))
        if a.preset not in presets:
            sys.exit(f"Unknown preset {a.preset!r}. Available: {', '.join(presets)}")
        agent, variables = presets[a.preset]["agent"], presets[a.preset].get("variables")

    turns = []
    with tempfile.TemporaryDirectory() as tmp:
        if not a.greeting_only:
            for item in (a.turns or [str(DEFAULT_TURN)]):
                path = Path(item)
                if item.lower().endswith(".wav"):
                    if not path.is_file():
                        sys.exit(f"No such file: {item}")
                    turns.append((path.name, nvcf.load_wav(path)))
                else:
                    turns.append((f'"{item}"', nvcf.load_wav(synthesize(item, tmp))))
        out_dir = a.output_dir or ROOT / "results" / f"{time.strftime('%Y%m%d-%H%M%S')}-{a.endpoint.replace('/', '-')}-{a.preset}"
        out_dir.mkdir(parents=True, exist_ok=True)
        try:
            ok = asyncio.run(run(a, cfg, key, agent, variables, turns, out_dir))
        except (AuthError, nvcf.Busy, LookupError, RuntimeError) as e:
            sys.exit(f"failed: {e}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
