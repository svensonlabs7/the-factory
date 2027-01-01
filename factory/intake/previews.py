"""Runs a factory PR's app so a person can look at it before merging: one preview at a time, started from the page at
/preview/<run_id> and opened at PREVIEW_URL. It shares the sandbox network with the builder, which holds the Claude token,
so the two never run together: a preview is refused while a run is in flight, and every run stops it before building."""
import contextlib
import http.client
import logging
import os
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse

SCRIPT = ".factory/preview.sh"  # in the target repo: installs, builds and serves the app
PAGE_URL = "https://dash.svensonlabs.dev/preview/{run_id}"
PREVIEW_URL = "https://preview.svensonlabs.dev"  # the tunnel sends this hostname to PORT
PORT = 7700
CONTAINER = "factory-preview"  # the name factory/build/preview.sh gives it
EXPIRED = 124  # preview.sh's exit code when the hour is up
MAX_AGE = 4500  # seconds before the adapter ends a preview itself: past preview.sh's hour, so only a stuck one gets here
STOP_TIMEOUT = 30  # seconds for a stopped preview to clean up, and for each docker call
OUTPUT_TAIL = 4000
log = logging.getLogger("factory.intake")


def _answers() -> bool:
    """Whether the app replies to HTTP at all. A connection alone proves nothing: the tunnel accepts it before the app is up."""
    connection = http.client.HTTPConnection("127.0.0.1", PORT, timeout=2)
    try:
        connection.request("GET", "/")
        connection.getresponse()
        return True
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


class _Preview:
    def __init__(self, run: dict):
        self.run = run
        self.state = "starting"  # then ready, and last stopped or failed
        self.came_up = False
        self.commit = ""
        self.started_at = time.time()
        self.cancelled = False
        self.process: Optional[subprocess.Popen] = None
        self.thread: Optional[threading.Thread] = None


class Previews:
    """The adapter passes in how to run the sandbox, its run records and its clones, so this reads no configuration."""

    def __init__(self, cmd: list[str], docker: str, output: Path, busy: Callable[[], bool], checkout: Callable[[dict], contextlib.AbstractContextManager[Path]]):
        self._cmd, self._docker, self._output, self._busy, self._checkout = cmd, docker, output, busy, checkout
        self._lock = threading.Lock()  # held to start or stop, so a run that begins now cannot miss a preview starting now
        self._launch = threading.Lock()  # held to launch the sandbox or cancel it
        self._current: Optional[_Preview] = None

    def start(self, run: dict) -> bool:
        """Replace whatever is running with this run's app. False, and nothing changes, while a run is in flight."""
        with self._lock:
            if self._busy():
                return False
            current = self._current
            if current and current.run["run_id"] == run["run_id"] and current.state in ("starting", "ready"):
                return True  # a second click or tab
            self._stop()
            self._current = preview = _Preview(run)
            preview.thread = threading.Thread(target=self._serve, args=(preview,), daemon=True)
            preview.thread.start()
            return True

    def stop(self) -> None:
        """Returns only once no preview container is left; raises if one will not go, so that a build does not start beside it."""
        with self._lock:
            self._stop()

    def _stop(self) -> None:
        if (preview := self._current) and preview.thread:
            with self._launch:
                preview.cancelled = True
            if preview.process:
                self._end(preview.process)
            preview.thread.join()
        self._remove()  # also when nothing is known to run: a restarted adapter does not know what the last one left
        left = subprocess.run([self._docker, "ps", "-aq", "--filter", f"name=^{CONTAINER}$"], capture_output=True, text=True, timeout=STOP_TIMEOUT, check=True)
        if left.stdout.strip():
            raise RuntimeError("the running preview could not be stopped")

    def _remove(self) -> None:
        subprocess.run([self._docker, "rm", "-f", CONTAINER], capture_output=True, timeout=STOP_TIMEOUT)

    def _end(self, process: subprocess.Popen) -> None:
        """Stop preview.sh and what it started. It removes its container itself unless it has to be killed."""
        if process.poll() is not None:
            return
        with contextlib.suppress(ProcessLookupError):  # it ended by itself meanwhile
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=STOP_TIMEOUT)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                self._remove()

    def _serve(self, preview: _Preview) -> None:
        try:
            with open(self._output, "w") as out:
                try:
                    with self._checkout(preview.run) as workdir:
                        preview.commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=workdir, capture_output=True, text=True, timeout=STOP_TIMEOUT).stdout.strip()
                        if not (workdir / SCRIPT).is_file():
                            raise RuntimeError(f"This PR has no {SCRIPT}, so the factory does not know how to start its app.")
                        with self._launch:
                            if preview.cancelled:
                                return
                            # Its own session, so stopping it reaches the script and everything it started.
                            preview.process = subprocess.Popen([*self._cmd, str(workdir), SCRIPT, str(PORT)], stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
                        while preview.process.poll() is None:
                            if preview.state == "starting" and _answers():
                                preview.state, preview.came_up = "ready", True
                            if time.time() - preview.started_at > MAX_AGE:
                                out.write(f"\nstopped: the preview passed {MAX_AGE // 60} minutes\n")
                                preview.cancelled = True
                                self._end(preview.process)
                                break
                            time.sleep(1)
                        if not preview.cancelled and preview.process.returncode != EXPIRED:
                            preview.state = "failed"
                except Exception as exc:
                    log.exception("The preview of run %s failed", preview.run["run_id"])
                    out.write(f"\n{exc}\n")
                    preview.state = "failed"
        finally:
            if preview.state != "failed":
                preview.state = "stopped"

    def tried(self, run_id: str) -> str:
        """The commit whose app came up for this run, or "": what an approval is about. Kept after it stops, until another starts."""
        current = self._current
        return current.commit if current and current.run["run_id"] == run_id and current.came_up else ""

    def status(self, run_id: str) -> dict:
        """What the preview page shows for this run."""
        current = self._current
        mine = current if current and current.run["run_id"] == run_id else None
        other = current if current and not mine and current.state in ("starting", "ready") else None
        return {
            "state": mine.state if mine else "off",
            "commit": mine.commit[:7] if mine else "",
            "started_at": mine.started_at if mine else None,
            "output": self._output.read_text(errors="replace")[-OUTPUT_TAIL:] if mine and mine.state == "failed" else "",
            "busy": self._busy(),
            "replaces": other.run["task"][:140] if other else "",
            "url": PREVIEW_URL,
        }


def own_page(request: Request) -> None:
    """The login cookie goes with a request from any page, the previewed app included, so only this site's own may act."""
    if urlsplit(request.headers.get("origin", "")).netloc != request.headers["host"]:
        raise HTTPException(status_code=403, detail="Only the preview page can do this")


def routes(previews: Previews, load: Callable[[str], Optional[dict]], verdict: Callable[[dict], dict]) -> APIRouter:
    """`load` returns a run's record, or None when there is none. `verdict` is what its page may say about it."""
    router = APIRouter()

    def known(run_id: str) -> dict:
        if not (run := load(run_id)):
            raise HTTPException(status_code=404, detail="Run not found")
        return run

    @router.get("/preview/{run_id}")
    def page(run_id: str):
        known(run_id)
        # Unframeable, so a previewed app cannot put the Start button under someone's click.
        return HTMLResponse(Path(__file__).with_name("preview.html").read_text(), headers={"X-Frame-Options": "DENY"})

    @router.get("/preview/{run_id}/state")
    def state(run_id: str):
        run = known(run_id)
        return {"task": (run.get("request") or run["task"])[:300], "pr_url": run.get("pr_url"), **verdict(run), **previews.status(run_id)}

    @router.post("/preview/{run_id}", dependencies=[Depends(own_page)])
    def start(run_id: str):
        run = known(run_id)
        if not previews.start(run):
            raise HTTPException(status_code=409, detail="A build is running")
        return previews.status(run_id)

    return router
