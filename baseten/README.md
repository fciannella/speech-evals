# Baseten deployments

Voice-agent deployments on Baseten, both served over an OpenAI Realtime-compatible WebSocket.

## Available models

| Model | Model ID | Deployment | Hardware | Type | Status |
|---|---|---|---|---|---|
| [voice-agent-b200-single-truss-nvidia](models/voice-agent-b200-single-truss-nvidia.md) | q461xm9w | qe7p091 (production) | 1x B200 | voice agent (WebSocket) | default going forward |
| [voice-agent-nvidia-super-vl](models/voice-agent-nvidia-super-vl.md) (chain) | owp9693j | production, AWS us-east-2 | H100 (STT, TTS) + B200 (LLM) | voice agent chain (WebSocket) | latest build, live |

## Docs
- [Realtime API (vendor doc, exported 2026-12-04)](docs/baseten-voice-agent-realtime-api.md): protocol, auth, delegation, capacity, known issues.

## Access
- **Auth:** `Authorization: Api-Key <key>` on the WebSocket handshake (not Bearer). Keys are issued by the owner of the workspace hosting each deployment. The chain and the single-B200 model may be in different workspaces, so the second has its own env var.
- **Keys:** copy `../.env.example` to `../.env` and fill in `BASETEN_API_KEY` (chain) and `BASETEN_API_KEY_SINGLE_B200`. Never commit keys.
- **Endpoint URLs:** [`endpoints.json`](endpoints.json).
- **Cold starts:** every component scales to zero after 15 idle minutes, and a cold start can take up to 20 minutes. The scripts retry through it.

## Scripts
| Script | Purpose |
|---|---|
| [`scripts/smoke_test.py`](scripts/smoke_test.py) | Warm up, open a session, send one text turn, print the reply, timings and save the audio |
| [`../harness/run_agent.py`](../harness/run_agent.py) | Run an agent (prompt + tools) or the open assistant over several text or audio turns; logs tool calls and latency |

```bash
pip install websockets==15.0.1 certifi
export BASETEN_API_KEY=...
python baseten/scripts/smoke_test.py --endpoint chain
python baseten/scripts/smoke_test.py --endpoint single-b200 --text "What is the capital of France?"
```

Status: `smoke_test.py` was written from the vendor protocol doc and has not been run against a live endpoint yet (no key so far). The single-B200 endpoint is assumed to use the same protocol as the chain; this is unconfirmed.
