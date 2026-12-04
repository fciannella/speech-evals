# voice-agent-b200-single-truss-nvidia

| Field | Value |
|---|---|
| Provider | Baseten |
| Model ID | `q461xm9w` |
| Deployment ID | `qe7p091` |
| Environment | production |
| Hardware | Single B200 |
| Endpoint | `wss://model-q461xm9w.api.baseten.co/environments/production/websocket` (WebSocket) |
| Dashboard | https://app.baseten.co/models/q461xm9w/overview |
| Account | Separate workspace from the chain (per vendor message); needs its own key |
| Status | Active; the vendor says this is the default setup going forward |

## Description
Single-B200 version of the voice-agent build. Everything else in the setup is the same as the chain version, [voice-agent-nvidia-super-vl](voice-agent-nvidia-super-vl.md).

## Reported results (vendor-reported, not yet reproduced by us)
- tau-bench and EVA: about the same as the chain setup.
- Latency: about 20-30% better than the chain setup.

## Our evals
| Date | Benchmark | Metric | Result | Notes |
|---|---|---|---|---|
| 2026-12-04 | smoke test (text turn, `smoke_test.py`) | passed | status completed; first audio 2.15 s; reply "A spider has eight legs." | Cold start: connected + session.created after 512 s. Single run, not a benchmark. |
| 2026-12-04 | `order-status` agent, 4 text turns (`harness/run_agent.py`) | passed | 3 tool calls, all with correct arguments; first audio 0.26-0.81 s including the tool round | Turn 4 (cancel a shipped order) was refused from conversation history without calling the tool. Single run. |
| 2026-12-04 | imported local agents with remote HTTPS tools (`harness/run_agent.py`, UI) | passed | 3-turn scheduling call: lookup, confirmation asked before cancelling, cancel; a long compliance greeting (about 24 s) spoken word for word | Two clean runs of three. In the first, a slow tool triggered the server's holding line and the old runner misread the turn order; fixed. |
| 2026-12-04 | slow tool (2.5 s) | observed | server speaks a holding line about 1 s after the tool call; first audio 1.2 s, answer audio 3.0 s | Not at 0.8 s delay. |

## Open questions / TODO
- Reproduce the tau-bench and EVA comparison and the latency numbers ourselves.
- Get a Baseten API key for the workspace that hosts the chain. Read it from `BASETEN_API_KEY`, never commit it. See the realtime doc in `../docs/`.
