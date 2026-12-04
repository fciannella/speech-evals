#!/usr/bin/env python3
"""Smoke test for a Baseten voice-agent Realtime endpoint.

Warms up (retrying through cold starts), opens a session, sends one text turn,
prints the reply transcript and timings, and saves the reply audio as a WAV.
Protocol per baseten/docs/baseten-voice-agent-realtime-api.md.

  pip install websockets==15.0.1 certifi
  export BASETEN_API_KEY=...
  python baseten/scripts/smoke_test.py --endpoint chain
"""
import argparse, asyncio, base64, json, os, ssl, sys, time, wave
from pathlib import Path

import certifi
import websockets

ENDPOINTS = json.loads((Path(__file__).parent.parent / "endpoints.json").read_text())


async def connect(url, key, max_wait):
    """Open the WebSocket, retrying through scale-to-zero cold starts (up to ~20 min)."""
    ctx = ssl.create_default_context(cafile=certifi.where())
    start, attempt = time.monotonic(), 0
    while True:
        attempt += 1
        try:
            return await websockets.connect(
                url,
                additional_headers={"Authorization": f"Api-Key {key}"},
                ssl=ctx, open_timeout=60, max_size=None,
            )
        except websockets.exceptions.InvalidStatus as e:
            if e.response.status_code == 401:
                sys.exit("401: API key rejected (wrong key or wrong workspace).")
            err = f"HTTP {e.response.status_code}"
        except (OSError, asyncio.TimeoutError, websockets.exceptions.WebSocketException) as e:
            err = type(e).__name__
        if time.monotonic() - start > max_wait:
            sys.exit(f"Could not connect after {attempt} attempts ({err}).")
        print(f"[warmup] attempt {attempt} failed ({err}); retrying in 15s "
              f"(cold start can take up to 20 min)", file=sys.stderr)
        await asyncio.sleep(15)


async def recv_until(ws, wanted, timeout):
    while True:
        ev = json.loads(await asyncio.wait_for(ws.recv(), timeout))
        if ev.get("type") == wanted:
            return ev
        if ev.get("type") == "error":
            sys.exit(f"server error: {ev}")


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--endpoint", choices=ENDPOINTS, default="chain")
    ap.add_argument("--url", help="override endpoint URL")
    ap.add_argument("--text", default="How many legs does a spider have?")
    ap.add_argument("--output", default="reply.wav")
    ap.add_argument("--max-wait", type=int, default=1200, help="seconds to wait for cold start")
    a = ap.parse_args()

    cfg = ENDPOINTS[a.endpoint]
    key = os.environ.get(cfg["api_key_env"]) or os.environ.get("BASETEN_API_KEY")
    if not key:
        sys.exit(f"Set {cfg['api_key_env']} (or BASETEN_API_KEY).")

    t0 = time.monotonic()
    ws = await connect(a.url or cfg["url"], key, a.max_wait)
    created = await recv_until(ws, "session.created", a.max_wait)
    print(f"connected + session.created after {time.monotonic() - t0:.1f}s; "
          f"model={created.get('session', {}).get('model')}")

    await ws.send(json.dumps({"type": "session.update", "session": {}}))
    await recv_until(ws, "session.updated", 60)

    await ws.send(json.dumps({"type": "conversation.item.create", "item": {
        "type": "message", "role": "user",
        "content": [{"type": "input_text", "text": a.text}]}}))
    t_send = time.monotonic()
    await ws.send(json.dumps({"type": "response.create"}))

    transcript, audio, first_audio = [], bytearray(), None
    while True:
        ev = json.loads(await asyncio.wait_for(ws.recv(), 60))
        t = ev.get("type")
        if t == "response.output_audio_transcript.delta":
            transcript.append(ev.get("delta", ""))
        elif t == "response.output_audio.delta":
            if first_audio is None:
                first_audio = time.monotonic() - t_send
            audio += base64.b64decode(ev.get("delta", ""))
        elif t == "response.done":
            status = ev.get("response", {}).get("status")
            break
        elif t == "error":
            sys.exit(f"server error: {ev}")

    with wave.open(a.output, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000)
        w.writeframes(bytes(audio))
    print(f"status={status}")
    print(f"first audio: {first_audio:.2f}s" if first_audio is not None else "no audio received")
    print(f"reply: {''.join(transcript)}")
    print(f"saved {len(audio)/48000:.1f}s of audio to {a.output}")
    await ws.close()


asyncio.run(main())
