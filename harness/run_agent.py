#!/usr/bin/env python3
"""Run an agent (prompt + client-side tools) against a realtime backend, turn by turn.

Each turn is either text or the path of a WAV file (mono PCM16, 24 kHz) that is streamed
as microphone audio. Prints transcripts, tool calls and latency, and writes a JSON log
and the reply audio to the output directory.

  python harness/run_agent.py --endpoint baseten/single-b200 --agent order-status \
      "Where is my order W1234567?" "Please cancel order W7654321." "Yes, cancel it."
  python harness/run_agent.py --endpoint baseten/chain baseten/assets/baseten_test_prompt.wav
"""
import argparse
import asyncio
import base64
import json
import sys
import time
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from harness.agents import answer_tool_calls, load_agents  # noqa: E402
from harness.realtime import (ROOT, SUPPORTED_PROTOCOLS, AuthError, api_key,  # noqa: E402
                              connect_with_retry, load_endpoints, load_env)

RATE = 24000
CHUNK = RATE * 2 // 50  # 20 ms of PCM16


def read_wav(path):
    with wave.open(str(path), "rb") as w:
        if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, RATE):
            sys.exit(f"{path}: must be mono PCM16 at {RATE} Hz")
        return w.readframes(w.getnframes())


async def stream_audio(ws, pcm):
    """Send audio in real time, then 2 s of silence so server VAD ends the turn."""
    data = pcm + bytes(RATE * 2 * 2)
    start = time.monotonic()
    for i in range(0, len(data), CHUNK):
        await ws.send(json.dumps({"type": "input_audio_buffer.append",
                                  "audio": base64.b64encode(data[i:i + CHUNK]).decode()}))
        await asyncio.sleep(max(0, start + (i + CHUNK) / (RATE * 2) - time.monotonic()))


async def wait_for(ws, wanted, timeout):
    while True:
        ev = json.loads(await asyncio.wait_for(ws.recv(), timeout))
        if ev.get("type") == wanted:
            return ev
        if ev.get("type") == "error":
            sys.exit(f"server error: {json.dumps(ev.get('error', ev))}")


TRACE = False
QUIET_EVENTS = ("response.content_part.added", "response.content_part.done", "response.output_item.added",
                "response.output_audio.done", "conversation.item.created", "response.function_call_arguments.done")


def trace(t0, ev, seen_audio):
    """Print one line per meaningful server event (with --trace)."""
    t = ev.get("type", "")
    rid = (ev.get("response_id") or ev.get("response", {}).get("id") or "")[-5:]
    ts = "{:7.2f}".format(time.monotonic() - t0) if t0 else "      -"
    if t == "response.output_audio.delta":
        if rid in seen_audio:
            return
        seen_audio.add(rid)
        detail = "first audio"
    elif t.endswith("delta") or t in QUIET_EVENTS:
        return
    elif t == "response.output_audio_transcript.done":
        detail = "said: " + ev.get("transcript", "")
    elif t == "response.output_item.done":
        detail = "item " + ev["item"].get("type", "") + " " + ev["item"].get("name", "")
    elif t == "response.done":
        r = ev.get("response", {})
        detail = "response.done {} {}".format(r.get("status"), [o.get("type") for o in r.get("output") or []])
    else:
        detail = t
    print(f"    . {ts} {rid:5} {detail}", file=sys.stderr)


async def run_turn(ws, runner, turn, timeout, greeting_event=None):
    """Run one user turn to the end of the agent's spoken answer, including tool rounds.
    With greeting_event, there is no user input: the agent speaks first.

    A turn with a tool call is not over at the next spoken response: when a tool is slow the
    server speaks a holding line ("Let me check on that for you.") as a response of its own.
    The answer is the first response created after the server has acknowledged the tool result."""
    is_audio = turn.lower().endswith(".wav") and not greeting_event
    rec = {"input": turn, "kind": "greeting" if greeting_event else "audio" if is_audio else "text",
           "user_transcript": None, "tools": [], "holding": [], "reply": "",
           "first_audio_s": None, "answer_audio_s": None, "total_s": None, "status": None}
    audio, sender, t0, seen_audio = bytearray(), None, None, set()
    texts, audio_at, tool_tasks = {}, {}, []
    pending_calls, armed, answer_id, awaiting_answer = set(), False, None, False
    if greeting_event:
        await ws.send(greeting_event)
        t0 = time.monotonic()
    elif is_audio:
        sender = asyncio.create_task(stream_audio(ws, read_wav(turn)))
    else:
        await ws.send(json.dumps({"type": "conversation.item.create", "item": {
            "type": "message", "role": "user", "content": [{"type": "input_text", "text": turn}]}}))
        await ws.send(json.dumps({"type": "response.create"}))
        t0 = time.monotonic()
    try:
        while True:
            ev = json.loads(await asyncio.wait_for(ws.recv(), timeout))
            t, rid = ev.get("type"), ev.get("response_id") or ev.get("response", {}).get("id")
            if TRACE:
                trace(t0, ev, seen_audio)
            if t == "input_audio_buffer.speech_stopped":
                t0 = time.monotonic()  # audio turns are timed from the end of speech
            elif t == "conversation.item.input_audio_transcription.completed":
                rec["user_transcript"] = ev.get("transcript")
            elif t == "response.output_audio_transcript.delta":
                texts[rid] = texts.get(rid, "") + ev.get("delta", "")
            elif t == "response.output_audio.delta":
                if rid not in audio_at and t0 is not None:
                    audio_at[rid] = round(time.monotonic() - t0, 3)
                audio += base64.b64decode(ev.get("delta", ""))
            elif t == "conversation.item.created" and ev.get("item", {}).get("type") == "function_call_output":
                pending_calls.discard(ev["item"].get("call_id"))
                armed = not pending_calls  # the server has every tool result: the next response is the answer
            elif t == "response.created" and armed:
                answer_id, armed = rid, False
            elif t == "response.done":
                rec["status"] = ev.get("response", {}).get("status")
                calls = [it for it in (ev.get("response", {}).get("output") or []) if it.get("type") == "function_call"]
                if calls and runner:
                    pending_calls |= {it.get("call_id") for it in calls}
                    awaiting_answer, answer_id, armed = True, None, False
                    if texts.get(rid):  # the model said something before calling the tool
                        rec["holding"].append(texts.pop(rid))
                    # Run the tools without blocking the event loop, so a holding line is seen as it arrives.
                    tool_tasks.append(asyncio.create_task(answer_tool_calls(ev, runner, ws.send)))
                elif awaiting_answer and rid != answer_id:
                    rec["holding"].append(texts.pop(rid, ""))  # spoken while the tool was running
                else:
                    rec["reply"] = texts.get(rid, "")
                    rec["answer_audio_s"] = audio_at.get(rid)
                    break
            elif t == "error":
                rec["status"] = "error: " + json.dumps(ev.get("error", ev))
                break
    finally:
        if sender:
            sender.cancel()
        for task in tool_tasks:
            if task.done() and not task.cancelled() and not task.exception():
                rec["tools"] += task.result()
            else:
                task.cancel()
    rec["first_audio_s"] = min(audio_at.values()) if audio_at else None
    if t0 is not None:
        rec["total_s"] = round(time.monotonic() - t0, 3)
    return rec, bytes(audio)


async def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("turns", nargs="+", help="user turns in order: text, or a path ending in .wav")
    ap.add_argument("--endpoint", required=True, help="<provider>/<name> from the endpoints.json files")
    ap.add_argument("--agent", help="agent directory name under agents/ (default: the backend's open assistant)")
    ap.add_argument("--no-greeting", action="store_true", help="skip the agent's greeting; the caller speaks first")
    ap.add_argument("--trace", action="store_true", help="print the server's events as they arrive")
    ap.add_argument("--output-dir", help="default: results/<time>-<endpoint>-<agent>")
    ap.add_argument("--max-wait", type=int, default=1200, help="seconds to wait for a cold start")
    ap.add_argument("--turn-timeout", type=float, default=90)
    a = ap.parse_args()

    global TRACE
    TRACE = a.trace
    load_env()
    endpoints, agents = load_endpoints(), load_agents()
    if a.endpoint not in endpoints:
        sys.exit(f"unknown endpoint {a.endpoint}; choose from: {', '.join(endpoints)}")
    cfg = endpoints[a.endpoint]
    if cfg.get("protocol") not in SUPPORTED_PROTOCOLS:
        sys.exit(f"{a.endpoint}: protocol {cfg.get('protocol')!r} is not supported by this harness")
    if a.agent and a.agent not in agents:
        sys.exit(f"unknown agent {a.agent}; choose from: {', '.join(agents)}")
    key = api_key(cfg)
    if not key:
        sys.exit(f"no API key: set {cfg['api_key_env']}")
    agent = agents[a.agent] if a.agent else None
    runner = agent.new_session() if agent else None

    t0 = time.monotonic()
    try:
        ws = await connect_with_retry(cfg, key, a.max_wait, log=lambda m: print(m, file=sys.stderr))
    except AuthError as e:
        sys.exit(f"401: {e}")
    created = await wait_for(ws, "session.created", a.max_wait)
    model = created.get("session", {}).get("model")
    print(f"connected in {time.monotonic() - t0:.1f}s; model={model}; agent={a.agent or 'none'}")
    await ws.send(json.dumps({"type": "session.update",
                              "session": agent.apply_to_session({}) if agent else {}}))
    await wait_for(ws, "session.updated", 60)

    out = Path(a.output_dir) if a.output_dir else ROOT / "results" / "{}-{}-{}".format(
        time.strftime("%Y%m%d-%H%M%S"), a.endpoint.replace("/", "_"), a.agent or "none")
    out.mkdir(parents=True, exist_ok=True)
    log = {"endpoint": a.endpoint, "agent": a.agent, "model": model,
           "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "turns": []}
    turns = list(enumerate(a.turns, 1))
    greeting = agent.greeting_event() if agent and not a.no_greeting else None
    if greeting:
        turns.insert(0, (0, agent.greeting))
    for i, turn in turns:
        rec, audio = await run_turn(ws, runner, turn, a.turn_timeout, greeting if i == 0 else None)
        log["turns"].append(rec)
        if i == 0:
            rec["exact"] = rec["reply"].strip() == agent.greeting.strip()
            print("\n[greeting] " + ("spoken as written" if rec["exact"] else "DIFFERS from agent.json"))
        else:
            shown = rec["user_transcript"] if rec["kind"] == "audio" else turn
            print(f"\n[turn {i}] user ({rec['kind']}): {shown}")
        for c in rec["tools"]:
            print(f"  tool: {c['name']}({c['arguments']}) -> {c['output']}" + ("" if c["ok"] else "  [FAILED]"))
        for h in rec["holding"]:
            print(f"  agent (holding line while the tool ran): {h}")
        print(f"  agent: {rec['reply']}")
        answer = f"; answer audio: {rec['answer_audio_s']} s" if rec["tools"] else ""
        print(f"  first audio: {rec['first_audio_s']} s{answer}; until response.done: {rec['total_s']} s; status: {rec['status']}")
        if audio:
            with wave.open(str(out / ("greeting.wav" if i == 0 else f"turn{i}.wav")), "wb") as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE)
                w.writeframes(audio)
    await ws.close()
    (out / "run.json").write_text(json.dumps(log, indent=2) + "\n")
    print(f"\nlog and audio saved to {out}")


if __name__ == "__main__":
    asyncio.run(main())
