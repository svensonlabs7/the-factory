"""Turns the sandboxed agent's tool calls into the live feed the Command dashboard shows. run_agent.py calls it for each
event it receives; the adapter's dashboard.feed reads the file. Stdlib only, so the tests can import it."""
import difflib
import json
import time
from pathlib import Path

EXCERPT = 8  # changed lines kept per edit, each cut to WIDTH, so the feed stays small
WIDTH = 160


def step(event, root: str) -> dict | None:
    """One feed line for a tool call, or None for any other event. A call reports when it starts and again when it ends,
    under the same id."""
    if type(event).__name__ != "ACPToolCallEvent":
        return None
    line = {"time": time.time(), "id": event.tool_call_id, "kind": event.tool_kind or "other", "status": event.status or "pending",
            "title": event.title.replace(f"{root}/", "").splitlines()[0][:WIDTH] if event.title.strip() else ""}
    for block in event.content or []:
        if isinstance(block, dict) and block.get("type") == "diff":
            # The SDK stores a block with Python names; the agent's own JSON uses camelCase.
            old, new = (block.get(f"{side}_text") or block.get(f"{side}Text") or "" for side in ("old", "new"))
            changed = [d for d in difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0) if d[0] in "+-"][2:]
            line.update(path=block["path"].removeprefix(f"{root}/"), added=sum(d[0] == "+" for d in changed),
                        removed=sum(d[0] == "-" for d in changed), lines=[d[:WIDTH] for d in changed[:EXCERPT]])
    return line


def recorder(path: Path, root: str):
    """The callback for Conversation. It never raises: a feed problem must not disturb the build."""
    def record(event) -> None:
        try:
            if line := step(event, root):
                with path.open("a") as feed:
                    feed.write(json.dumps(line) + "\n")
        except Exception as exc:
            print(f"steps feed: {exc!r}", flush=True)
    return record
