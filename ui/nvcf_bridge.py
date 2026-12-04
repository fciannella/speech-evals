"""Bridge between the page and an NVCF voice agent.

The page speaks OpenAI-Realtime-style JSON events. The NVCF agent speaks Pipecat Protobuf
frames, holds its agents on the server and runs the tools itself. This module translates,
so that the page needs to know very little about the difference:

  page -> agent   input_audio_buffer.append (PCM16 24 kHz, base64) -> 16 kHz audio frames.
                  Silence is sent whenever the microphone is not, like an open phone line,
                  because the server needs continuous audio to notice the end of a turn.
  agent -> page   speech, transcripts and tool events become the events the page already
                  handles, plus a few x_proxy.* and x_nvcf.* events described in ui/README.md.
"""
import array
import asyncio
import base64
import collections
import json
import sys
import time

import websockets
from aiohttp import WSMsgType

from harness import nvcf
from harness.realtime import AuthError

PAGE_RATE = 24000
SILENCE = bytes(nvcf.FRAME_BYTES)


class Downsampler:
    """PCM16 24 kHz -> 16 kHz, streaming. Three input samples make two output samples."""

    def __init__(self):
        self.left = array.array("h")
        self.prev = 0
        self.out = bytearray()

    def feed(self, pcm):
        """Add 24 kHz audio; return the complete 20 ms frames (640 bytes at 16 kHz) now available."""
        x = array.array("h")
        x.frombytes(pcm[:len(pcm) & ~1])
        if sys.byteorder == "big":
            x.byteswap()
        x = self.left + x
        n = len(x) // 3 * 3
        y = array.array("h", bytes(2 * (n // 3 * 2)))
        prev, j = self.prev, 0
        for i in range(0, n, 3):
            a, b, c = x[i], x[i + 1], x[i + 2]
            y[j] = (prev + 2 * a + b) >> 2      # smoothed sample at the first position
            y[j + 1] = (b + c) >> 1             # midpoint of the other two
            prev, j = c, j + 2
        self.prev, self.left = prev, x[n:]
        if sys.byteorder == "big":
            y.byteswap()
        self.out += y.tobytes()
        frames = []
        while len(self.out) >= nvcf.FRAME_BYTES:
            frames.append(bytes(self.out[:nvcf.FRAME_BYTES]))
            del self.out[:nvcf.FRAME_BYTES]
        return frames


def session_info(ready, preset_name):
    models = {k: v.get("id") for k, v in (ready.get("models") or {}).items() if isinstance(v, dict)}
    return {
        "type": "x_proxy.session_info", "preset": preset_name, "agent": ready.get("agent"),
        "label": ready.get("agent_label", ""), "greeting": (ready.get("first_message") or "").strip(),
        "tools": ready.get("tools") or [], "voice": ready.get("voice"), "models": models,
        "pipeline": (ready.get("pipeline") or {}).get("mode", "single"),
        "revision": ready.get("service_revision"),
        "limits": {k: ready.get(k) for k in ("session_timeout_seconds", "idle_timeout_seconds",
                                             "tool_timeout_seconds", "reply_max_tokens", "context_tokens")},
        "features": {"text_input": False, "cancel": False, "voices": False},
    }


async def run(browser, cfg, key, preset_name, preset, variables):
    """Serve one browser connection. `browser` is a prepared aiohttp WebSocketResponse."""
    send = browser.send_json

    async def fail(message):
        await send({"type": "error", "error": {"message": message}})
        await browser.close()

    await send({"type": "x_proxy.connecting"})
    try:
        up = await nvcf.connect(cfg, key, max_wait=30, log=lambda _: None)
    except (AuthError, nvcf.Busy, LookupError) as e:
        return await fail(str(e))
    except Exception as e:  # DNS, TLS, timeout
        return await fail(f"upstream connect failed: {type(e).__name__}")
    await send({"type": "x_proxy.connected"})
    try:
        ready, _ = await nvcf.configure(up, preset["agent"], variables)
    except Exception as e:
        await up.close()
        return await fail(str(e) or f"session setup failed: {type(e).__name__}")
    info = session_info(ready, preset_name)
    await send({"type": "session.created", "session": {"model": info["models"].get("llm")}})
    await send(info)

    last_mic = [0.0]

    async def agent_to_page():
        texts = collections.deque(maxlen=30)   # generated texts: {"id", "text", "kind"}
        open_work, calls = set(), {}
        state = {"n": 0, "speaking": None, "turns": 0, "answered": False}

        async def new_response(text, kind):
            state["n"] += 1
            item = {"id": f"resp_{state['n']}", "text": text, "kind": kind, "done": False}
            texts.append(item)
            await send({"type": "response.created", "response": {"id": item["id"]}})
            await send({"type": "response.output_audio_transcript.delta", "response_id": item["id"],
                        "delta": text, "x_kind": kind})
            return item

        async def tool_done(call_id, name, output, ok):
            call = calls.pop(call_id, None)
            if call is None:
                return  # already reported (an error is followed by a result for the same call)
            await send({"type": "x_proxy.tool_result", "name": name or call["name"],
                        "arguments": json.dumps(call["arguments"], ensure_ascii=False),
                        "output": json.dumps(output, ensure_ascii=False), "ok": ok,
                        "ms": round((time.monotonic() - call["t"]) * 1000), "where": "server"})

        async for raw in up:
            if not isinstance(raw, (bytes, bytearray)):
                continue
            kind, value = nvcf.decode(raw)
            if kind == "audio":
                if value["pcm"]:
                    await send({"type": "response.output_audio.delta",
                                "response_id": state["speaking"]["id"] if state["speaking"] else None,
                                "delta": base64.b64encode(value["pcm"]).decode(), "rate": value["sample_rate"]})
                continue
            if kind != "message":
                continue
            etype, data = value.get("type"), value.get("data") or {}
            if etype == "user-started-speaking":
                await send({"type": "input_audio_buffer.speech_started"})
            elif etype == "user-llm-text":
                await send({"type": "conversation.item.input_audio_transcription.completed",
                            "transcript": data.get("text", "")})
            elif etype == "user-stopped-speaking":
                state["turns"] += 1
                state["answered"] = False
                await send({"type": "input_audio_buffer.speech_stopped"})
            elif etype == "bot-transcription":
                # Generated text. While backend work is open it is a progress line, not the answer.
                text = data.get("text", "").strip()
                if text:
                    await new_response(text, "progress" if open_work else "answer")
            elif etype == "bot-output" and data.get("spoken_status") == "new":
                # A sentence starts playing. Find the text it belongs to; the greeting has none.
                sentence = data.get("text", "").strip()
                item = next((x for x in reversed(texts) if sentence and sentence in x["text"]), None)
                if item is None and sentence:
                    item = await new_response(sentence, "answer" if state["turns"] else "greeting")
                if item:
                    state["speaking"] = item
                    if item["kind"] == "answer" and state["turns"] and not state["answered"]:
                        state["answered"] = True
                        await send({"type": "x_proxy.answer_audio"})
            elif etype == "bot-stopped-speaking":
                # The text that was playing is finished (a pause between sentences also lands here).
                item = state["speaking"]
                if item and not item["done"]:
                    item["done"] = True
                    await send({"type": "response.done", "response": {"id": item["id"]}})
            elif etype == "bot-interrupted":
                await send({"type": "x_proxy.interrupted"})
            elif etype == "server-message":
                kind2 = data.get("type", "")
                if kind2 == "session.error":
                    await send({"type": "error", "error": {"message": str(data.get("error") or data)}})
                elif kind2 == "tool.call":
                    calls[data.get("call_id")] = {"name": data.get("name"), "arguments": data.get("arguments"),
                                                  "t": time.monotonic()}
                    await send({"type": "x_nvcf.tool_call", "note": data.get("name", "")})
                elif kind2 == "tool.result":
                    result = data.get("result")
                    failed = isinstance(result, dict) and result.get("status") == "error"
                    await tool_done(data.get("call_id"), data.get("name"), result, not failed)
                elif kind2 == "tool.error":
                    await tool_done(data.get("call_id"), data.get("name"),
                                    {"error": data.get("error"), "code": data.get("code")}, False)
                elif kind2 == "tool.cancelled":
                    await tool_done(data.get("call_id"), data.get("name"), "cancelled", False)
                elif kind2 == "agent.routing":
                    await send({"type": "x_nvcf.routing",
                                "note": f"{data.get('action')} ({data.get('seconds', 0):.1f}s)"})
                elif kind2 == "agent.delegation":
                    started = data.get("state") == "started"
                    (open_work.add if started else open_work.discard)(data.get("delegation_id"))
                    await send({"type": "x_nvcf.backend_work", "note": data.get("state", "")
                                + ("" if started else f" ({data.get('seconds', 0):.1f}s)")})
                elif kind2.endswith("error") or kind2 == "context.trimmed":
                    await send({"type": "x_nvcf." + kind2.split(".", 1)[-1],
                                "note": str(data.get("code") or data.get("error") or "")[:200]})
        await send({"type": "x_proxy.closed", "code": up.close_code, "reason": up.close_reason or ""})

    async def page_to_agent():
        down = Downsampler()
        async for msg in browser:
            if msg.type == WSMsgType.TEXT:
                if '"input_audio_buffer.append"' in msg.data[:80]:
                    last_mic[0] = time.monotonic()
                    for frame in down.feed(base64.b64decode(json.loads(msg.data).get("audio", ""))):
                        await up.send(nvcf.audio_frame(frame))
                # Everything else the page sends (session.update, response.cancel, typed text)
                # has no counterpart on this backend and is dropped.
            elif msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                break

    async def line_silence():
        due = time.monotonic()
        while True:
            if time.monotonic() - last_mic[0] > 0.1:
                await up.send(nvcf.audio_frame(SILENCE))
            due += 0.02
            await asyncio.sleep(max(0, due - time.monotonic()))

    tasks = [asyncio.ensure_future(f()) for f in (agent_to_page, page_to_agent, line_silence)]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        try:
            await up.close()
        except websockets.exceptions.WebSocketException:
            pass
        await browser.close()
