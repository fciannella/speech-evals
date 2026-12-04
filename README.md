# speech-evals

Tracking evals and deployments of voice / speech models: endpoint details, how to connect, and scripts to test them.

| Provider | Contents |
|---|---|
| [baseten](baseten/README.md) | Voice-agent chain and single-B200 deployments (Realtime WebSocket API) |

| [ui](ui/README.md) | Local web UI to talk to any listed backend (mic or text) |

## Conventions
- One directory per provider, each with a `README.md` (available models, access, how to run), `models/` (one file per model), `docs/` (vendor docs) and `scripts/`.
- Secrets come from environment variables or a git-ignored `.env`. See `.env.example`.
- Eval results go in each model file's "Our evals" table. Raw outputs go in `results/` (git-ignored).
