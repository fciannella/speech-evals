"""NVCF voice-agent client: Pipecat Protobuf framing, the WebSocket handshake and session setup.

The wire format is one serialized Pipecat `Frame` per binary WebSocket message. Only two
variants matter here, so they are encoded by hand and no protobuf package is needed:

    Frame { oneof frame { AudioRawFrame audio = 2; MessageFrame message = 4; } }
    AudioRawFrame { bytes audio = 3; uint32 sample_rate = 4; uint32 num_channels = 5; }
    MessageFrame  { string data = 1; }     # JSON text

Caller audio is PCM16 mono 16 kHz, agent audio PCM16 mono 22.05 kHz, events are JSON.
"""
import array
import asyncio
import json
import os
import ssl
import sys
import wave
from pathlib import Path

import certifi
import websockets

from harness.realtime import AuthError

PROTOCOL = "pipecat-protobuf"
IN_RATE = 16000          # caller audio sent to the agent
FRAME_BYTES = 640        # 20 ms of PCM16 mono at 16 kHz
RETRY_STATUSES = {502, 503, 504}


class Busy(Exception):
    """Every replica is in a call (HTTP 503 on the handshake) and the wait ran out."""


# ---------------------------------------------------------------- protobuf framing

def _varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _read_varint(buf, i):
    shift = value = 0
    while True:
        b = buf[i]
        i += 1
        value |= (b & 0x7F) << shift
        if not b & 0x80:
            return value, i
        shift += 7


def _fields(buf):
    """Yield (field_number, value) for every field; unknown wire types are skipped safely."""
    i, n = 0, len(buf)
    while i < n:
        tag, i = _read_varint(buf, i)
        num, wire = tag >> 3, tag & 7
        if wire == 0:
            value, i = _read_varint(buf, i)
        elif wire == 2:
            size, i = _read_varint(buf, i)
            value, i = buf[i:i + size], i + size
        elif wire == 1:
            value, i = buf[i:i + 8], i + 8
        elif wire == 5:
            value, i = buf[i:i + 4], i + 4
        else:
            raise ValueError(f"unsupported protobuf wire type {wire}")
        yield num, value


def _ld(num, payload):
    return _varint(num << 3 | 2) + _varint(len(payload)) + payload


def audio_frame(pcm, sample_rate=IN_RATE, channels=1):
    """One binary message carrying a chunk of PCM16 audio."""
    return _ld(2, _ld(3, pcm) + _varint(4 << 3) + _varint(sample_rate) + _varint(5 << 3) + _varint(channels))


def message_frame(obj):
    """One binary message carrying a JSON event."""
    return _ld(4, _ld(1, json.dumps(obj).encode()))


def decode(buf):
    """Return ("audio", {"pcm", "sample_rate", "channels"}), ("message", dict) or (None, None)."""
    for num, value in _fields(bytes(buf)):
        if num == 2:
            a = {"pcm": b"", "sample_rate": 0, "channels": 0}
            for n, v in _fields(value):
                if n == 3:
                    a["pcm"] = v
                elif n == 4:
                    a["sample_rate"] = v
                elif n == 5:
                    a["channels"] = v
            return "audio", a
        if num == 4:
            for n, v in _fields(value):
                if n == 1:
                    return "message", json.loads(v.decode())
    return None, None


# ---------------------------------------------------------------- endpoint settings

def routing(cfg):
    """Function and version ids for an endpoint, from the entry itself or the env vars it names."""
    fid = cfg.get("function_id") or os.environ.get(cfg.get("function_id_env", ""), "")
    vid = cfg.get("function_version_id") or os.environ.get(cfg.get("function_version_id_env", ""), "")
    return fid.strip(), vid.strip()


def missing_settings(cfg):
    """Names of the env vars that still need a value before this endpoint can be called."""
    fid, vid = routing(cfg)
    need = []
    if not fid:
        need.append(cfg.get("function_id_env", "function_id"))
    if not vid:
        need.append(cfg.get("function_version_id_env", "function_version_id"))
    return need


def load_presets(provider_dir):
    """Agent presets for a provider: ({name: {"agent", "variables", "description"}}, file or None).

    Read from <provider>/local/presets.json, which is git-ignored because preset ids and
    variables belong to one deployment.
    """
    f = Path(provider_dir) / "local" / "presets.json"
    if not f.is_file():
        return {}, None
    return json.loads(f.read_text()), f


# ---------------------------------------------------------------- connection

async def connect(cfg, key, max_wait=60, log=print):
    """Open the WebSocket, pinned to the function version. Waits up to max_wait seconds for a free replica.

    Raises AuthError on 401/403, Busy when no replica frees up in time, LookupError on 404.
    """
    fid, vid = routing(cfg)
    headers = {"Authorization": f"Bearer {key}", "function-id": fid, "function-version-id": vid}
    ctx = ssl.create_default_context(cafile=certifi.where())
    loop = asyncio.get_event_loop()
    deadline, attempt = loop.time() + max_wait, 0
    while True:
        attempt += 1
        try:
            return await websockets.connect(
                cfg["url"], additional_headers=headers, ssl=ctx, open_timeout=30, close_timeout=5,
                ping_interval=20, ping_timeout=20, max_size=4 * 1024 * 1024)
        except websockets.exceptions.InvalidStatus as e:
            status = e.response.status_code
            if status in (401, 403):
                raise AuthError(f"HTTP {status}: key not authorized for this function "
                                "(a 403 can also be a capacity or origin rejection)") from e
            if status == 404:
                raise LookupError("HTTP 404: wrong function or version id, or that version is not active") from e
            if status not in RETRY_STATUSES:
                raise
            if loop.time() >= deadline:
                raise Busy(f"HTTP {status}: no free replica after {max_wait}s") from e
            delay = float(e.response.headers.get("Retry-After", 1) or 1)
            log(f"[busy] attempt {attempt}: HTTP {status}; retrying in {delay:.0f}s")
            await asyncio.sleep(min(max(delay, 1), 10))


async def configure(ws, agent, variables=None, timeout=30):
    """Select a server-side agent preset. Returns (session.ready payload, all handshake events).

    Must be sent before any audio, within 20 s of connecting. A preset cannot change on a live socket.
    """
    msg = {"type": "session.configure", "agent": agent}
    if variables is not None:
        msg["variables"] = variables
    await ws.send(message_frame(msg))
    events = []
    loop = asyncio.get_event_loop()
    deadline = loop.time() + timeout
    while True:
        raw = await asyncio.wait_for(ws.recv(), max(0.1, deadline - loop.time()))
        kind, ev = decode(raw)
        if kind != "message":
            continue
        events.append(ev)
        data = ev.get("data") or {}
        if ev.get("type") == "server-message" and data.get("type") == "session.error":
            raise RuntimeError(f"session rejected: {data.get('error') or data}")
        if ev.get("type") == "server-message" and data.get("type") == "session.ready":
            return data, events


# ---------------------------------------------------------------- audio helpers

def load_wav(path, rate=IN_RATE):
    """Read a PCM16 WAV and return mono PCM16 bytes at `rate` (linear resampling, first channel)."""
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError(f"{path}: only 16-bit PCM WAV files are supported")
        channels, src_rate = w.getnchannels(), w.getframerate()
        samples = array.array("h")
        samples.frombytes(w.readframes(w.getnframes()))
    if sys.byteorder == "big":
        samples.byteswap()
    if channels > 1:
        samples = samples[::channels]
    if not samples:
        raise ValueError(f"{path}: empty audio")
    if src_rate != rate:
        n = int(len(samples) * rate / src_rate)
        step, last = src_rate / rate, len(samples) - 1
        out = array.array("h", bytes(2 * n))
        for i in range(n):
            pos = i * step
            j = int(pos)
            frac = pos - j
            a = samples[j]
            b = samples[j + 1] if j < last else a
            out[i] = int(a + (b - a) * frac)
        samples = out
    if sys.byteorder == "big":
        samples.byteswap()
    return samples.tobytes()


def chunks(pcm, size=FRAME_BYTES):
    """Split PCM into fixed 20 ms frames, zero-padding the last one."""
    for i in range(0, len(pcm), size):
        c = pcm[i:i + size]
        yield c if len(c) == size else c + bytes(size - len(c))


def save_wav(path, pcm, rate):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(pcm))
