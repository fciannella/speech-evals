# NVCF deployment

A Nemotron voice agent running as an NVIDIA Cloud Functions (NVCF) function: speech recognition, the language model and speech synthesis run together in one container per GPU, reached over a single WebSocket.

It differs from the [Baseten deployments](../baseten/README.md) in three ways that matter to a client:

| | Baseten | NVCF |
|---|---|---|
| Wire format | OpenAI-Realtime-style JSON events, audio as base64 | One binary Pipecat Protobuf frame per message, events as JSON inside a frame |
| Agent (prompt, tools, greeting) | Sent by the client on every session | Lives on the server; the client selects a preset by id and passes per-call variables |
| Tool calls | Run in the client | Run on the server, as HTTPS requests; the client only sees `tool.call` and `tool.result` events |
| Caller input | Audio or typed text | Audio only (PCM16 mono, 16 kHz) |
| Agent audio | PCM16 mono, 24 kHz | PCM16 mono, 22.05 kHz |
| Idle behaviour | Scales to zero, cold start of several minutes | Replicas stay warm; each takes one call at a time |

## Access

Three values are needed, all read from the environment or the git-ignored `../.env` (see `../.env.example`):

| Variable | Meaning |
|---|---|
| `NVCF_API_KEY` or `NVCF_API_KEY_FILE` | Key authorized to invoke the function, or the path of a file that holds it |
| `NVCF_FUNCTION_ID` | The function |
| `NVCF_FUNCTION_VERSION_ID` | The version to call. It changes with every release, so it is pinned on each connection |

The function owner supplies all three. They go on the WebSocket handshake as headers:

```http
Authorization: Bearer <key>
function-id: <function id>
function-version-id: <version id>
```

The URL is in [`endpoints.json`](endpoints.json). Despite the `grpc` hostname this is an ordinary WebSocket; no gRPC client is involved.

**Capacity.** One replica serves one call. A script run holds a replica from connect to hang-up, so keep test calls short and do not run them while a benchmark is using the deployment. When every replica is busy the handshake returns HTTP 503 with `Retry-After`; the scripts retry for `--max-wait` seconds.

## Agent presets

The deployment decides which agents exist. It lists them in the `session.capabilities` event sent on connect, including whether each one requires variables. The client selects one before sending any audio:

```json
{"type": "session.configure", "agent": "<agent id>", "variables": {"<name>": "<value>"}}
```

The server answers with `session.ready`, which reports the agent, its tools and greeting, the exact model ids and revisions, the generation settings and the session limits. Save it with every result; the script does.

Which presets to call, and with which variables, is kept in `local/presets.json`, which is git-ignored because preset ids and variables are specific to a deployment. Copy [`presets.example.json`](presets.example.json) to `local/presets.json` and fill it in.

## Scripts

| Script | Purpose |
|---|---|
| [`scripts/smoke_test.py`](scripts/smoke_test.py) | Place a call: select a preset, record the greeting, play caller turns, print and save transcripts, tool calls and timings |
| [`../harness/nvcf.py`](../harness/nvcf.py) | The client library the script uses: frame encoding, handshake, session setup, WAV resampling |

```bash
python3 -m venv .venv && .venv/bin/pip install -r ui/requirements.txt    # once, from the repo root
.venv/bin/python nvcf/scripts/smoke_test.py --list                       # endpoints, presets, missing settings
.venv/bin/python nvcf/scripts/smoke_test.py --preset <name> --greeting-only
.venv/bin/python nvcf/scripts/smoke_test.py --preset <name> "I lost my debit card." second-turn.wav
```

A turn is a WAV file (any sample rate, 16-bit; it is resampled to 16 kHz) or a quoted sentence, which the macOS `say` command turns into caller speech. With no turns, the script plays `baseten/assets/baseten_test_prompt.wav`. `--trace` also writes every event to `events.jsonl`.

Output goes to `results/<time>-nvcf-<endpoint>-<preset>/`: `run.json`, `session-ready.json`, `session-capabilities.json`, and one WAV for the greeting and for each turn's reply.

## What the script measures

The script behaves like a phone line: it sends a 20 ms audio frame every 20 ms for the whole call, silence when the caller is not speaking. The server decides when the caller has finished.

All turn times are counted from the end of the caller's audio:

| Field | Meaning |
|---|---|
| `heard_s` | The server closed the caller's turn and passed the transcript to the model. This is the end-of-speech wait |
| `first_audio_s` | First agent audio of any kind, which may be a progress line such as "let me check" |
| `answer_audio_s` | The first sentence of the real answer started playing |
| `done_s` | The agent stopped speaking |

When the deployment runs in its frontend/backend mode, a small frontend model routes each turn and may speak progress lines while the backend works with the tools. The script labels each spoken sentence `progress` or `answer` from the `agent.delegation` events: text generated while backend work is open is progress. A turn is over when the agent has stopped speaking, no backend work is open and nothing has arrived for `--quiet` seconds.

Trailing silence inside a WAV file counts as waiting time, so compare timings only between runs that use the same recordings.

## Protocol summary

Each WebSocket message is one serialized Pipecat `Frame`, with no length prefix:

```proto
message Frame { oneof frame { AudioRawFrame audio = 2; MessageFrame message = 4; } }
message AudioRawFrame { bytes audio = 3; uint32 sample_rate = 4; uint32 num_channels = 5; }
message MessageFrame { string data = 1; }   // JSON
```

`harness/nvcf.py` encodes and decodes these two variants by hand, so no Protobuf package is needed. The encoding was checked byte for byte against generated bindings, and the decoder against full Pipecat frames.

Events the script uses:

| Event | Meaning |
|---|---|
| `server-message` / `session.capabilities`, `session.ready`, `session.error` | Handshake |
| `user-transcription`, `user-llm-text` | Partial transcripts; the final text given to the model |
| `bot-transcription` | Text of a reply as generated |
| `bot-output` with `spoken_status: "new"` | A sentence starts playing |
| `bot-started-speaking`, `bot-stopped-speaking`, `bot-interrupted` | Agent audio activity; barge-in |
| `server-message` / `tool.call`, `tool.result`, `tool.error` | Tool calls made by the server. `recoverable: true` means the session continues, not that the action succeeded |
| `server-message` / `agent.routing`, `agent.delegation`, `llm.generation` | Frontend/backend routing, backend work start and end, token counts per model call |

The server closes the socket with code 1000 when the agent hangs up.

## Tested

2026-12-04, against the live deployment, with synthetic caller speech from `say`. Single runs, not a benchmark.

- Greeting-only calls on two presets: connected, configured, greeting spoken and saved.
- One-turn and two-turn calls: the caller's speech was transcribed correctly, the agent answered, tool calls and their results were logged, reply audio saved.
- Error paths: a wrong version id (404), a bad key (401), an unknown agent id (`session.error`) and missing settings each stop with a clear message.
- In one two-turn call the model used all ten tool rounds allowed for a reply, and the connection then closed in the middle of the turn. That run did not record the close code; the script now does. A repeat of the same call finished normally.
- **Not tested:** recorded human callers, barge-in, calls longer than a minute, and several calls at once.

## Not here yet

- `harness/run_agent.py` does not speak this protocol; use `scripts/smoke_test.py`. The [UI](../ui/README.md) does, through `ui/nvcf_bridge.py`.
- The HTTP API for registering custom agents on the server is not wrapped by any script.
