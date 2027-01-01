"""The PR description the factory writes, which the QA gate also reads the task and the plan from."""
import re

from factory.intake import board, previews

NOTES = ("guide", "plan")  # the sections after the task. Plan is last because qa-gate.yml hands the reviewer everything from its heading on


def first_line(text: str) -> str:
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def _demote(text: str) -> str:
    """A line inside the task that starts with "#" would otherwise read as one of the PR description's own section
    headings to the gate's extraction (an `awk`/`sed` anchored on "^## Task"/"^## Plan"). GitHub still renders it as
    a heading (CommonMark tolerates up to 3 leading spaces), so this is invisible to a human reading the PR."""
    return re.sub(r"(?m)^#", r" #", text)


def text(run: dict) -> str:
    """The PR description: metadata first, then the task (untruncated, so the gate can judge scope against the
    whole request, not a 200-character fragment) and each note, each under its own heading, task first. Metadata
    ahead of every heading keeps it out of whichever section the gate extracts; nothing follows the last section, so
    GitHub's 65,536-character PR body limit is the only remaining cap on how much a task plus its notes can hold."""
    body = f"Factory build {run['run_id']}"
    if run.get("closes"):
        body += f"\n\nCloses #{run['closes']}"
    body += board.pr_line(run)
    if run.get("preview"):
        body += f"\n\n[Preview the app]({previews.PAGE_URL.format(run_id=run['run_id'])}) (operator login)"
    if run.get("scans"):
        body += "\n\nRead before the sandbox started: " + ", ".join(f"{name.replace('_', ' ')} {verdict}" for name, verdict in run["scans"].items())
    for name in ("task", *NOTES):
        section = _demote(run["task"]) if name == "task" else run.get(name)
        if section:
            body += f"\n\n## {name.title()}\n\n{section}"
    return body
