#!/usr/bin/env python3
"""Import an agent from a folder of plain files into agents-local/ (git-ignored).

The source folder holds:
  system-prompt.txt   the system prompt
  first-message.txt   optional: the greeting the agent speaks first
  tools.json          optional: a list of tools, each with name, description, parameters
                      (JSON Schema) and endpoint (https URL that receives the arguments)

  python harness/import_agent.py /path/to/folder my-agent --voice Magpie-Multilingual.EN-US.Aria

The files are copied as they are; nothing is rewritten. Use this for definitions that must
stay out of the public repo, such as a partner's benchmark agents.
"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from harness.agents import LOCAL_AGENTS_DIR, Agent  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", type=Path)
    ap.add_argument("name", help="agent name: letters, digits, dash, underscore")
    ap.add_argument("--voice")
    ap.add_argument("--description", default="")
    ap.add_argument("--force", action="store_true", help="replace an existing local agent of that name")
    a = ap.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", a.name):
        sys.exit("invalid agent name")
    files, sums = {}, {}
    for f in ("system-prompt.txt", "first-message.txt", "tools.json"):
        p = a.source / f
        if p.exists():
            raw = p.read_bytes()
            files[f], sums[f] = raw.decode("utf-8"), hashlib.sha256(raw).hexdigest()
    if "system-prompt.txt" not in files:
        sys.exit(f"{a.source}: no system-prompt.txt")
    prompt, greeting = files["system-prompt.txt"], files.get("first-message.txt", "").strip()
    placeholders = sorted(set(re.findall(r"\{\{([A-Za-z_]+)\}\}", prompt + greeting)))
    if placeholders:
        sys.exit("this agent needs per-call variables, which the harness does not support yet: "
                 + ", ".join(placeholders))
    tools = json.loads(files.get("tools.json", "[]"))
    no_endpoint = [t["name"] for t in tools if "endpoint" not in t]
    if no_endpoint:
        sys.exit("tools without an endpoint need a handler, which this importer cannot write: "
                 + ", ".join(no_endpoint))
    agent = {"description": a.description or f"Imported from {a.source.name}",
             "instructions": prompt}
    if greeting:
        agent["greeting"] = greeting
    if a.voice:
        agent["voice"] = a.voice
    agent["tools"] = [{"type": "function", **{k: t[k] for k in ("name", "description", "parameters", "endpoint")}}
                      for t in tools]
    agent["source"] = {"folder": str(a.source.resolve()), "sha256": sums}
    out = LOCAL_AGENTS_DIR / a.name
    if out.exists() and not a.force:
        sys.exit(f"{out} exists; use --force to replace it")
    out.mkdir(parents=True, exist_ok=True)
    (out / "agent.json").write_text(json.dumps(agent, indent=2, ensure_ascii=False) + "\n")
    loaded = Agent(out, local=True)  # validates endpoints
    print(f"wrote {out / 'agent.json'}: {len(prompt)} prompt characters, "
          f"{len(loaded.tools)} tools, greeting {'yes' if greeting else 'no'}")


if __name__ == "__main__":
    main()
