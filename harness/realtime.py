"""Shared helpers: endpoint registry, key loading and the upstream WebSocket connection."""
import asyncio
import json
import os
import ssl
import time
from pathlib import Path

import certifi
import websockets

ROOT = Path(__file__).resolve().parent.parent
SUPPORTED_PROTOCOLS = {"openai-realtime"}


class AuthError(Exception):
    """The endpoint rejected the API key (HTTP 401)."""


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
    """Return {"<provider>/<name>": cfg} from every <provider>/endpoints.json in the repo."""
    eps = {}
    for f in sorted(ROOT.glob("*/endpoints.json")):
        for name, cfg in json.loads(f.read_text()).items():
            eps[f"{f.parent.name}/{name}"] = cfg
    return eps


def api_key(cfg):
    """Key for an endpoint: the env var it names, else the file named by <that var>_FILE."""
    name = cfg["api_key_env"]
    key = os.environ.get(name)
    if not key and os.environ.get(name + "_FILE"):
        f = Path(os.environ[name + "_FILE"]).expanduser()
        key = f.read_text().strip() if f.is_file() else None
    if not key and name.startswith("BASETEN"):
        key = os.environ.get("BASETEN_API_KEY")
    return key


async def connect(cfg, key, open_timeout=90):
    """Open the upstream WebSocket once. Raises AuthError on 401, other exceptions on failure."""
    ctx = ssl.create_default_context(cafile=certifi.where())
    try:
        return await websockets.connect(
            cfg["url"], additional_headers={"Authorization": f"Api-Key {key}"},
            ssl=ctx, open_timeout=open_timeout, max_size=None)
    except websockets.exceptions.InvalidStatus as e:
        if e.response.status_code == 401:
            raise AuthError("API key rejected (wrong key or wrong workspace)") from e
        raise


async def connect_with_retry(cfg, key, max_wait=1200, log=print):
    """Connect, retrying through scale-to-zero cold starts for up to max_wait seconds."""
    start, attempt = time.monotonic(), 0
    while True:
        attempt += 1
        try:
            return await connect(cfg, key, open_timeout=60)
        except AuthError:
            raise
        except Exception as e:  # timeout, DNS, 5xx while the deployment starts
            if time.monotonic() - start > max_wait:
                raise
            log(f"[warmup] attempt {attempt} failed ({type(e).__name__}); retrying in 15s")
            await asyncio.sleep(15)
