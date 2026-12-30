"""Runs a command that starts a container on a clone, and stops both when it passes its time limit. The adapter uses it for
the agent (factory/build/run_agent.py) and for another repo's own tests (factory/build/run_tests.sh)."""
import logging
import os
import signal
import subprocess
from pathlib import Path
from typing import Optional

COMMAND_TIMEOUT = 300  # seconds for a docker call
TIMEOUT_GRACE = 30  # seconds a timed-out command's SIGTERM gets before the process group is SIGKILLed
log = logging.getLogger("factory.intake")


def _stop_containers(workdir: Path, docker: str) -> None:
    """Stop every container whose volume mount is `workdir`. The sandbox runs with --rm, so this both ends the
    container and removes it. Never raises: a stuck or missing docker must not stop the round from finishing
    as a timeout, it only means the container outlives the run a little longer."""
    try:
        ids = subprocess.run(
            [docker, "ps", "-q", "--filter", f"volume={workdir}"],
            capture_output=True, text=True, timeout=COMMAND_TIMEOUT,
        ).stdout.split()
        if ids:
            subprocess.run([docker, "stop", *ids], capture_output=True, text=True, timeout=COMMAND_TIMEOUT)
    except Exception:
        log.exception("Failed to stop the sandbox container for %s", workdir)


def run(cmd: list[str], workdir: Path, timeout: int, out, docker: str, env: Optional[dict] = None) -> Optional[int]:
    """Run a command that starts a container on `workdir`; its exit code, or None if it passed `timeout`.
    Its own session, so a timeout can SIGTERM/SIGKILL the whole process group, not just this one process."""
    process = subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT, start_new_session=True, env=env)
    try:
        return process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        _stop_containers(workdir, docker)
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=TIMEOUT_GRACE)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        return None
