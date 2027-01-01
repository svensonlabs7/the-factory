"""What the gate's `tests` lane says about another repo's own tests. The adapter runs them (factory/build/run_tests.sh);
this turns the result into a review ending PASS or BLOCK, like the other lanes, so reviews.gate treats them alike."""
from typing import Optional

from factory.intake.reviews import REVIEW_NOT_RUN

SCRIPT = ".factory/test.sh"
TIMEOUT = 900  # seconds, install included
ADD_IT = (f"This repo has no {SCRIPT}, so nothing proves its tests pass. Add it: a bash script, run from the repo's root, "
          "that installs the dependencies, builds, and runs every test, and exits non-zero when any step fails "
          "(start it with `set -euo pipefail`).")
MISSING = f"{ADD_IT}\n\n**BLOCK**"


def review(code: Optional[int], output: str, script_changed: bool) -> str:
    """`code` is run_tests.sh's exit code, or None when it passed TIMEOUT."""
    if code not in (0, 1, None):
        return f"{REVIEW_NOT_RUN}: the sandbox could not run the tests (exit code {code}). Rerun the run."
    said = {0: "passed", 1: "failed", None: f"did not finish in {TIMEOUT // 60} minutes"}[code]
    text = f"`{SCRIPT}` {said} in a fresh sandbox."
    if script_changed:
        text += f" This PR changes `{SCRIPT}` itself, so check that it still runs every test."
    return f"{text}\n\n~~~~\n{output.strip().replace('~~~~', '')}\n~~~~\n\n**{'BLOCK' if code or code is None else 'PASS'}**"
