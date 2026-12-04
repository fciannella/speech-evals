# Voice agent tester UI

A local web UI to talk to any realtime voice backend listed in a `<provider>/endpoints.json`, using mic or text, optionally as one of the repo's agents (prompt plus tools). It shows transcripts, tool calls and per-turn latency (time to first audio, running median).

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
Add an entry to `<provider>/endpoints.json` (`url`, `api_key_env`, `description`). It appears in the dropdown after a server restart. The UI speaks the OpenAI-Realtime-style protocol (see `baseten/docs/`); a backend that differs needs an adapter. Endpoints with another `protocol`, such as the NVCF one, are listed as unsupported for now.

## Cold starts
Baseten components scale to zero. After idle time, Connect can take several minutes (the proxy waits up to 90 s per attempt; click Connect again if it times out).

## Agents
The **Agent** dropdown lists the directories under `agents/` and the git-ignored `agents-local/`. With an agent selected, the local server adds its prompt, voice and tools to the session and executes the tool calls itself; the page shows each call and its result in the transcript. The side panel lists the agent's tools with their parameters, descriptions and where each one runs (a local mock handler, or forwarded to a remote host), and its greeting, which the agent speaks as soon as the session is ready (untick "speak the greeting" to have the caller speak first). The system prompt box is filled in from the agent and can be edited before connecting. See [docs/agents-and-harnesses.md](../docs/agents-and-harnesses.md).

Typing a message while the agent is speaking cancels the reply in progress, like speaking over it.

## Tested
- Proxy end to end against both Baseten endpoints, streaming `baseten/assets/baseten_test_prompt.wav` as mic audio: transcribed correctly, spoken reply returned.
- Page driven in headless Chrome (fake mic device): connect, text turns with replies and latency metrics, mic start, on both endpoints.
- `order-status` agent in headless Chrome on single-B200: three turns, three tool calls shown and answered correctly, both when waiting for each reply and when typing over it.
- Greeting and tools panel in headless Chrome on single-B200: the greeting appeared as the first agent message, word for word; with the box unticked the agent stayed silent until the first user turn.
- Slow tool (2.5 s) in headless Chrome: the backend's holding line appeared first, then the tool result, then the answer.
- An imported local agent with four remote HTTPS tools in headless Chrome: greeting, lookup, confirmation and cancellation over three turns, with each tool result shown.
- **Not tested by a person:** real microphone speech, audio playback quality and spoken barge-in. Headless Chrome cannot judge those.
