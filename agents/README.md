# Agents

One directory per agent: `agent.json` (prompt, optional greeting and voice, tool schemas) and `tools.py` (one function per tool). Format, tool-call flow and how to run them: [docs/agents-and-harnesses.md](../docs/agents-and-harnesses.md).

Agents that cannot be published go in `agents-local/` (git-ignored); `harness/import_agent.py` imports one from plain prompt and tool files.

| Agent | Description | Tools |
|---|---|---|
| [order-status](order-status) | Online-shop phone support, invented data | `get_order_status`, `cancel_order` |
