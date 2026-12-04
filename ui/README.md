# Voice agent tester UI

A local web UI to talk to any realtime voice backend listed in a `<provider>/endpoints.json`, using mic or text. It shows transcripts and per-turn latency (time to first audio, running median).

```bash
python3 -m venv .venv && .venv/bin/pip install -r ui/requirements.txt
.venv/bin/python ui/server.py          # http://127.0.0.1:8787  (--port to change)
```

Open the page in **Chrome** (it needs a browser that honours a 24 kHz `AudioContext` and AudioWorklet), pick a backend, click **Connect**, then **Start mic** or type. Speaking over the agent interrupts it (barge-in). **Stop reply** sends `response.cancel`.

## How it works
Browsers cannot set an `Authorization` header on a WebSocket, and keys must not reach the page. So the page connects to `/ws?endpoint=<provider>/<name>` on the local server, which opens the upstream WebSocket with the key. The server:
- binds to `127.0.0.1` only;
- connects only to endpoints defined in the repo's `*/endpoints.json` (unknown ids get a 404);
- reads keys from the environment or the git-ignored `.env` (`KEY=VALUE` lines, or a single bare value taken as `BASETEN_API_KEY`).

## Adding a backend
Add an entry to `<provider>/endpoints.json` (`url`, `api_key_env`, `description`). It appears in the dropdown after a server restart. The UI speaks the OpenAI-Realtime-style protocol (see `baseten/docs/`); a backend that differs would need a small adapter.

## Cold starts
Baseten components scale to zero. After idle time, Connect can take several minutes (the proxy waits up to 90 s per attempt; click Connect again if it times out).

## Tested
- Proxy end to end against both Baseten endpoints, streaming `baseten/assets/baseten_test_prompt.wav` as mic audio: transcribed correctly, spoken reply returned.
- Page driven in headless Chrome (fake mic device) against single-B200 and the chain: connect, text turn with reply and latency metrics, mic start.
- **Not tested by a person:** real microphone speech, audio playback quality and barge-in. Headless Chrome cannot judge those.
