# voice-agent-nvidia-super-vl (chain)

| Field | Value |
|---|---|
| Provider | Baseten (Chain) |
| Chain ID | `owp9693j` |
| Deployment ID | `7qrjnzv3` (deployed 2026-12-02 20:03 UTC) |
| Environment | production |
| Region | AWS us-east-2 (US) |
| Endpoint | `wss://chain-owp9693j.api.baseten.co/environments/production/websocket` (WebSocket) |
| Dashboard | https://app.baseten.co/chains/owp9693j/overview |
| Status | Latest build, live |

## Components
| Stage | Model | Hardware |
|---|---|---|
| STT | Nemotron 3.5 Transcribe | H100 |
| LLM | Nemotron 3.5 Super VL (NVFP4 + MTP) | B200 |
| TTS | Magpie multilingual | H100 |
| Backend | GLM-5.3 / GLM-5.3-Fast delegation | off by default |

## Realtime API (summary; full vendor doc: [../docs/baseten-voice-agent-realtime-api.md](../docs/baseten-voice-agent-realtime-api.md))
- OpenAI Realtime-compatible WebSocket. Auth header is `Authorization: Api-Key <BASETEN_API_KEY>` (not Bearer). The key must belong to the workspace that hosts the chain; a bad key gets HTTP 401 at the handshake.
- Flow: `session.update`, then `session.updated`. Text input: `conversation.item.create` + `response.create`. Audio input: base64 in `input_audio_buffer.append` (about 20 ms per event) with server VAD (threshold 0.5, 300 ms prefix padding, 450 ms silence).
- Audio formats: PCM 24 kHz (default) or 16 kHz, and G.711 mu-law 8 kHz. Output voice is set with `audio.output.voice` (default `Magpie-Multilingual.EN-US.Mia`).
- Backend delegation: `x_delegation: {model: zai-org/GLM-5.3-Fast | zai-org/GLM-5.3, api_key}` in `session.update`. With it on, a turn produces several `response.done` events. A turn is finished when the backend `mcp_call` state is `idle` and no response is open.
- Vendor client: `baseten_realtime_client.py` plus `baseten_test_prompt.wav` (Google Drive links are in the vendor doc; not downloaded yet).
- Vendor-run checks on 2026-12-03 passed. First audio took 0.5-3.1 s (under 1 s for most turns).

## Operational caveats (affect eval design)
- **Scale to zero after 15 min idle.** Cold start can take up to 20 min. Open a warm-up session and wait for `session.created` before any run.
- Idle sessions may close after 300 s.
- One replica per component; the LLM and orchestrator are set to 32 concurrent requests. Not load-tested, so agree a session target with Baseten before load tests.
- Backend calls bill to the API key's org and count against its rate limits.

## Known issues (vendor-reported)
- ASR sometimes transcribes questions as answers (for example "What is the capital of Japan?" became "The capital of Japan is Tokyo.") and the agent then replies to that text. This is intermittent.
- With the backend on and no matching client tool, the agent may say it is checking and then stop without an answer.

## Notes
- This is presumably the "chain" that the single-B200 model is compared against. The single-B200 model uses the same setup on one GPU. See [voice-agent-b200-single-truss-nvidia](voice-agent-b200-single-truss-nvidia.md). Confirm this.
- The single-B200 model is the stated default going forward, so this chain may be the baseline.

## Our evals
| Date | Benchmark | Metric | Result | Notes |
|---|---|---|---|---|
| 2026-12-04 | smoke test (text turn, `smoke_test.py`) | passed | status completed; first audio 1.09 s; reply "A spider has eight legs." | Cold start: connected + session.created after 188 s. Single run, not a benchmark. |
| 2026-12-04 | tool-call probe, 1 text turn with `get_order_status` | passed | tool called with correct argument; spoken answer used the result | Same event sequence as single-B200. |
| 2026-12-04 | open assistant, 1 audio turn + 1 text turn (`harness/run_agent.py`) | passed | audio transcribed exactly; first audio 0.43 s (audio turn), 0.33 s (text turn) | Warm endpoint, single run. |
