"""The sprint board: a trigger's "issue" is an issue number in FACTORY_BOARD_REPO, and the run reports its steps there
as comments, in the words the board repo's workflow moves Status on (AGENTS.md there). The factory only writes to the
board and never reads it, so issue text never reaches a build."""

import logging
import os
import subprocess
from typing import Optional

log = logging.getLogger(__name__)

REPO = os.environ.get("FACTORY_BOARD_REPO", "")  # "owner/name"; empty turns the board off
TIMEOUT = 20  # seconds per gh call; recovery at startup reports through here, so it must stay cheap


def pr_line(run: dict) -> str:
    """The PR description's link to the issue. An onboarding PR is only the issue's first step, so it must not close it."""
    if not (REPO and run.get("issue")):
        return ""
    return f"\n\n{'Part of' if run.get('onboarding') else 'Closes'} {REPO}#{run['issue']}"


def tell(gh: str, run: dict, text: str, blocked: Optional[bool] = None) -> None:
    """Comment `text` on the run's issue, and add (True) or remove (False) the `blocked` label if asked. Does nothing for
    a run without one. Best effort and never retried: the board is a view of the work, a repeated comment would move
    Status twice, and a failure is logged and never stops the run. Each call is on its own, so a comment that fails does
    not cost a stopped run its label, which is what moves Status to Blocked."""
    issue = run.get("issue")
    if not (REPO and issue):
        return
    calls = [["issue", "comment", str(issue), "-R", REPO, "--body", text]]
    if blocked is not None:
        calls.append(["issue", "edit", str(issue), "-R", REPO, "--add-label" if blocked else "--remove-label", "blocked"])
    for args in calls:
        try:
            result = subprocess.run([gh, *args], capture_output=True, text=True, timeout=TIMEOUT)
            if result.returncode:
                log.error("Could not update board issue %s#%s (gh issue %s): %s", REPO, issue, args[1], result.stderr.strip()[-300:])
        except Exception:
            log.exception("Could not update board issue %s#%s (gh issue %s)", REPO, issue, args[1])


def finish(gh: str, run: dict, status: str, reason: str) -> None:
    """Report how the run ended: ready to merge, or why it stopped, with the issue labelled blocked."""
    if status == "completed":
        tell(gh, run, f"The gate passed: {run.get('pr_url')} is ready to merge.")
    else:
        tell(gh, run, f"Factory run {run.get('run_id')} stopped ({status}): {reason[:300]}", blocked=True)
