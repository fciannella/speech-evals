# speech-evals

Tracking evals and deployments of voice / speech models: endpoint details, how to connect, and scripts to test them.

| Directory | Contents |
|---|---|
| [baseten](baseten/README.md) | Voice-agent chain and single-B200 deployments (Realtime WebSocket API) |
| [nvcf](nvcf/README.md) | Voice agent on NVIDIA Cloud Functions (Pipecat Protobuf WebSocket, server-side agents) |
| [ui](ui/README.md) | Local web UI to talk to any listed backend (mic or text) |
| [agents](agents/README.md) | Agent definitions: prompt plus tools with mock handlers |
| [harness](harness/run_agent.py) | Runs an agent against a backend turn by turn; logs tool calls and latency |
| [docs](docs/agents-and-harnesses.md) | How agents, tools and harnesses work on each provider |

## Conventions
- One directory per provider, each with a `README.md` (available models, access, how to run), `models/` (one file per model), `docs/` (vendor docs) and `scripts/`.
- Secrets come from environment variables or a git-ignored `.env`. See `.env.example`.
- Eval results go in each model file's "Our evals" table. Raw outputs go in `results/` (git-ignored).
