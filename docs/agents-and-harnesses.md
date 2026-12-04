# Agents and harnesses

How to give a hosted voice agent its own prompt and tools, and how the harness in this repo does it. Everything in the Baseten sections was verified against both live endpoints on 2026-12-04 unless marked otherwise.

## Terms

- **Backend:** a hosted voice pipeline (speech recognition, LLM, speech synthesis) behind one WebSocket, listed in a `<provider>/endpoints.json`.
- **Agent:** what the voice pipeline should be for one call: a system prompt, an optional voice and a set of tools. In this repo, a directory under [`agents/`](../agents).
- **Harness:** the code that runs an agent against a backend: it configures the session, feeds the caller's turns, executes tool calls and records what happened. In this repo, [`harness/`](../harness).

## Baseten: the client defines the agent

There is no agent to create or register on the Baseten side. The endpoint is an open assistant, and each session is configured by the client that opens it. Nothing persists between sessions, so the client sends the whole definition every time.

After `session.created`, send one `session.update`:

```json
{"type": "session.update", "session": {
  "instructions": "You are a phone support agent for an online shop. ...",
  "tools": [{"type": "function", "name": "get_order_status",
             "description": "Look up the current status of a customer order.",
             "parameters": {"type": "object",
                            "properties": {"order_id": {"type": "string"}},
                            "required": ["order_id"]}}],
  "tool_choice": "auto",
  "audio": {"output": {"voice": "Magpie-Multilingual.EN-US.Aria"}}
}}
```

`session.updated` echoes the applied settings. `session.created` lists the available voices in `session.x_providers.tts.voices`.

### Tools run in the client

The model never calls your tool. It asks the client to, and waits for the result:

| Step | Direction | Event |
|---|---|---|
| 1 | server → client | `response.output_item.done` with `item.type: "function_call"`, `item.name`, `item.call_id` and `item.arguments` (a JSON string). The same item is in `response.done` under `response.output`. |
| 2 | client | Run the function: local code, a mock, or an HTTP call to your own service. |
| 3 | client → server | `conversation.item.create` with `item: {"type": "function_call_output", "call_id": "<same id>", "output": "<JSON string>"}` |
| 4 | client → server | `response.create`, so the model speaks an answer that uses the result |
| 5 | server → client | a second response with the spoken reply (`response.output_audio.delta`, `response.output_audio_transcript.delta`, then `response.done`) |

Notes from the live runs:

- The response that carries a tool call has no audio. The caller hears nothing until step 5, so tool latency adds directly to time to first audio.
- A user turn is finished at the first `response.done` that contains no `function_call` item, not at the first `response.done`.
- Arguments also stream as `response.function_call_arguments.delta` and `.done`; the harness ignores those and reads the finished item.
- The first response of a session with a two-sentence prompt and one tool reported 2,964 input tokens, so the server adds a sizeable amount of its own context. We have not looked into what it is.

**Not verified here:** the vendor's optional larger backend model (`x_delegation` in `session.update`). According to the vendor doc, with it on the backend continues by itself after a `function_call_output`, so step 4 must be skipped, and one user turn produces several responses. This harness does not support that mode yet.

## The agent format in this repo

```
agents/<name>/
  agent.json   description, instructions, optional voice, tools
  tools.py     one Python function per tool
```

- `tools` in `agent.json` uses the function schema shown above, unchanged.
- Each tool needs a function of the same name in `tools.py`. It receives the tool's arguments as keyword arguments and returns any JSON-serialisable value. Loading fails if a tool has no handler.
- `tools.py` is imported fresh for every session, so module-level mock data is per-session state: an order cancelled in one call is back in the next.
- A handler that raises, an unknown tool name or malformed arguments are returned to the model as `{"error": "..."}` and marked as failed in the log. The session continues.

[`agents/order-status`](../agents/order-status) is the worked example: a shop support agent with `get_order_status` and `cancel_order` over three invented orders.

To add an agent, copy that directory, edit the prompt and schemas, and write the handlers. A handler can also forward to an HTTP service if the tool logic lives elsewhere.

## Running an agent

Command line, for scripted and repeatable runs:

```bash
.venv/bin/python harness/run_agent.py --endpoint baseten/single-b200 --agent order-status \
    "Where is my order W1234567?" "Please cancel order W7654321." "Yes, cancel it."
```

Each positional argument is one user turn: text, or the path of a WAV file (mono PCM16, 24 kHz) that is streamed as microphone audio. Without `--agent` the backend's open assistant is used. The run prints transcripts, tool calls and timings, and writes `run.json` and one reply WAV per turn under `results/` (git-ignored).

Timings: `first audio` is measured from sending a text turn, or from the server's end-of-speech event for an audio turn, and includes any tool rounds. `until response.done` is not a latency figure: the server paces audio at roughly speaking speed, so it grows with the length of the reply.

Web UI, for talking to the agent: pick the backend and the agent in [the tester](../ui/README.md). The local server adds the agent's tools to the session and executes the calls; the page shows each call and result in the transcript. The system prompt box is filled in from the agent and can be edited before connecting.

## Other providers

Providers differ in where the agent lives. Baseten is entirely client-defined, as above. Others may hold agent definitions on the server or call tools as remote HTTP endpoints, in which case a local `tools.py` cannot be reached and the harness needs a different adapter. `harness/` currently supports only endpoints whose `protocol` is `openai-realtime`; this section will be filled in as providers are added.
