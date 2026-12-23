"""The sprint board: a trigger's "issue" is an issue number in FACTORY_BOARD_REPO, and the run reports its steps there
as comments, in the words the board repo's workflow moves Status on (AGENTS.md there). The factory only writes to the
board and never reads it, so issue text never reaches a build."""

import logging
import os
import subprocess

log = logging.getLogger(__name__)

REPO = os.environ.get("FACTORY_BOARD_REPO", "")  # "owner/name"; empty turns the board off
TIMEOUT = 20  # seconds per gh call; recovery at startup reports through here, so it must stay cheap


def pr_lines(run: dict) -> str:
    """The PR description's links to the issues it is for: the board's (an onboarding PR is only that issue's first step,
    so it must not close it), and the one in this repo that send.sh --issue sent."""
    lines = f"\n\nCloses #{run['closes']}" if run.get("closes") else ""
    if REPO and run.get("issue"):
        lines += f"\n\n{'Part of' if run.get('onboarding') else 'Closes'} {REPO}#{run['issue']}"
    return lines


def tell(gh: str, run: dict, text: str, blocked: bool = False) -> None:
    """Comment `text` on the run's issue, and add the `blocked` label if asked. Does nothing for a run without one.
    Best effort and never retried: the board is a view of the work, a repeated comment would move Status twice, and a
    failure is logged and never stops the run."""
    issue = run.get("issue")
    if not (REPO and issue):
        return
    calls = [["issue", "comment", str(issue), "-R", REPO, "--body", text]]
    if blocked:
        calls.append(["issue", "edit", str(issue), "-R", REPO, "--add-label", "blocked"])
    try:
        for args in calls:
            subprocess.run([gh, *args], check=True, capture_output=True, timeout=TIMEOUT)
    except Exception:
        log.exception("Could not update board issue %s#%s", REPO, issue)


def finish(gh: str, run: dict, status: str, reason: str) -> None:
    """Report how the run ended: ready to merge, or why it stopped, with the issue labelled blocked."""
    if status == "completed":
        tell(gh, run, f"The gate passed: {run.get('pr_url')} is ready to merge.")
    else:
        tell(gh, run, f"Factory run {run.get('run_id')} stopped ({status}): {reason[:300]}", blocked=True)
