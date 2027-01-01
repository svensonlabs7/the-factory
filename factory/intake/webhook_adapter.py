# Runs Claude Code in an OpenHands Docker sandbox with the Pro subscription — no API key required

"""
Webhook adapter for The Factory intake pipeline.
Receives tasks via HTTP, builds each in a sandbox, publishes a PR, and fixes what the QA gate blocks.

Endpoints:
  POST /trigger   — start a new factory run, for this repo or an allow-listed one (repo: "owner/name")
  GET  /status/:run_id — poll run state
  GET  /health    — liveness check, the runs in flight and the commit loaded
  GET  /ready     — 200 when a run could ship right now, else 503 and the problems
  GET  /command   — the operations dashboard, fed by GET /command/data
  /preview/:run_id — start and open a run's app (factory/intake/previews.py)
"""

import fcntl
import functools
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware
from pydantic import BaseModel, Field

from factory.intake import auth, board, dashboard, previews, readiness, repo_tests, reviews, sandbox
from factory.intake.usage_limit import usage_limit_wait

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

WEBHOOK_SECRET = os.environ.get("FACTORY_WEBHOOK_SECRET", "")
# Agents run with permission prompts off, so an unsigned trigger would be remote code execution.
if not WEBHOOK_SECRET:
    raise RuntimeError("FACTORY_WEBHOOK_SECRET must be set")
# During a rotation the old secret stays valid. An empty value means none: "" must never become an HMAC key.
WEBHOOK_SECRETS = [s for s in (WEBHOOK_SECRET, os.environ.get("FACTORY_WEBHOOK_SECRET_PREVIOUS", "")) if s]
FACTORY_ROOT = Path(os.environ.get("FACTORY_ROOT", "/Users/labs/projects/the-factory"))
# Runs the agent in an OpenHands Docker sandbox. Called as: <command> <workdir> <prompt> <timeout-seconds>.
AGENT_CMD = shlex.split(os.environ.get("FACTORY_AGENT_CMD", f"uv run -q --frozen --script {FACTORY_ROOT}/factory/build/run_agent.py"))
# Runs another repo's own tests in a fresh container, with no agent or token. Called as: <command> <workdir> <script>.
TEST_CMD = shlex.split(os.environ.get("FACTORY_TEST_CMD", f"{FACTORY_ROOT}/factory/build/run_tests.sh"))
# Serves a PR's app from a sandbox, for a person to look at. Called as: <command> <workdir> <script> <port>.
PREVIEW_CMD = shlex.split(os.environ.get("FACTORY_PREVIEW_CMD", f"{FACTORY_ROOT}/factory/build/preview.sh"))
AGENT_TIMEOUT = 1800  # 30-minute cap on a build round; the only hard deadline (the agent's own limit is an idle timeout)
# Repos a trigger may name besides this one: FACTORY_REPOS in .env, comma separated "owner/name". Anything else is a 403.
ALLOWED_REPOS = {r.strip().lower() for r in os.environ.get("FACTORY_REPOS", "").split(",") if r.strip()}
REPO_URL = os.environ.get("FACTORY_REPO_URL", "https://github.com/{repo}.git")
# Read a clone before the sandbox runs anything in it: repo_scan.py on every round, and agent_check.py (one model pass)
# when a repo is onboarded. The commands are overridable only because the tests' FACTORY_ROOT is a temporary clone
# without them. SCAN_TIMEOUT covers either one, so it must stay above their own OSV_TIMEOUT and CLAUDE_TIMEOUT.
SCAN_CMD = shlex.split(os.environ.get("FACTORY_SCAN_CMD", f"python3 {FACTORY_ROOT}/factory/qa/repo_scan.py"))
AGENT_CHECK_CMD = shlex.split(os.environ.get("FACTORY_AGENT_CHECK_CMD", f"python3 {FACTORY_ROOT}/factory/qa/agent_check.py"))
SCAN_TIMEOUT = 400
# A repo the factory has not worked in gets an onboarding run first (onboard_task.md), whose PR adds this file.
ENV_PROOF = ".factory/env.md"
REVIEW_STANDARD = (Path(__file__).with_name("review_standard.md")).read_text().strip()  # in both builder task files
ONBOARD_TASK = (Path(__file__).with_name("onboard_task.md")).read_text()
# A trigger with "new": true creates the repo first (factory/qa/create.sh, which also finishes a creation that stopped
# part-way), but only under this owner; empty turns it off.
NEW_REPO_OWNER = os.environ.get("FACTORY_NEW_REPO_OWNER", "").lower()
NEW_REPO_VISIBILITY = os.environ.get("FACTORY_NEW_REPO_VISIBILITY", "private")
CREATE_CMD = shlex.split(os.environ.get("FACTORY_CREATE_CMD", f"{FACTORY_ROOT}/factory/qa/create.sh"))
NEW_APP_TASK = (Path(__file__).with_name("new_app_task.md")).read_text()
GH_BIN = os.environ.get("GH_BIN", "gh")
DOCKER_BIN = os.environ.get("DOCKER_BIN", "docker")
# A blocked PR gets this many fix rounds, each by a fresh builder, before the run escalates to HEARTBEAT.
MAX_RETRIES = 2
NEW_WORK_FIX_ROUNDS = 4  # an onboarding or a new app is a lot of fresh content for the reviewers, so it gets more fix rounds
CHECKS_TIMEOUT = 1200  # seconds to wait for the required checks, per round
CHECKS_POLL = 15
RETRY_DELAYS = (2, 8)  # seconds before the second and third tries of a command that is safe to repeat
TRANSIENT = re.compile(r"(?i)HTTP 5\d\d|connection (reset|refused|closed)|could not resolve host|unexpected disconnect|"
                       r"TLS handshake timeout|i/o timeout|temporary failure")  # worth retrying; anything else is not
COMMAND_TIMEOUT = 300  # seconds for any single git or gh call, so a hang cannot hold the queue
READY_TIMEOUT = 10  # seconds for each readiness probe
MIN_FREE_DISK = 5 * 2**30  # bytes free a run needs for its clone and build
NOTES_DIR = ".git/factory"  # the builder's plan.md and guide.md; inside .git, so `git add -A` never commits them
NOTES = ("guide", "plan")  # the PR description's order. Plan is last because qa-gate.yml hands the reviewer everything from its heading on
NOTE_LIMIT = 20000  # characters kept of each note
FINDINGS_LIMIT = 12000  # caps one round's own review text (tail) and the combined rendered history (prefix, oldest rounds first)
LOG_TAIL = 4000  # characters of a failed run's log kept as findings
# Contract with .github/workflows/qa-gate.yml: its workflow name, and the artifact each lane uploads.
GATE_WORKFLOW = "qa-gate"
REVIEW_ARTIFACT = "review-{check}"
REVIEW_NOT_RUN = reviews.REVIEW_NOT_RUN  # what a review says when its reviewer failed (qa-gate.yml and reviews.gate)
LOG_DIR = FACTORY_ROOT / ".factory-logs"
MAX_PENDING = 5  # /trigger answers 429 while this many runs are queued, running or in QA
MAX_RUNS_PER_DAY = 30  # ... or once this many were queued in the last 24 hours
REPLAY_DIR = LOG_DIR / "replay"
REJECTION_WINDOW = 3600  # seconds of rejections counted ...
REJECTION_BURST = 20  # ... and how many of them raise an open incident in HEARTBEAT.md
REJECTION_LOG_MAX = 5_000_000  # bytes; past this rejected.jsonl stops growing, so a flood cannot fill the disk
RUN_RETENTION_DAYS = 30  # at startup, a finished run's .meta.json, .log and .actions.jsonl are pruned once older than this
IN_FLIGHT = ("queued", "running", "qa")
# Each run gets its own clone here, under the home directory because the Docker VM mounts only that.
RUNS_DIR = FACTORY_ROOT.parent / "the-factory-runs"
HEARTBEAT_FILE = FACTORY_ROOT / "HEARTBEAT.md"
ALIVE_INTERVAL = 60  # seconds between alive_at stamps, so a watcher can tell idle from dead
REPLAY_DIR.mkdir(parents=True, exist_ok=True)
# One adapter per FACTORY_ROOT. A second one (a debugging uvicorn, a second plist, a restart racing the old process)
# would mark the live run's work as error in _recover and build alongside it, so it must not get past this line.
# The open file keeps the lock for the life of the process; the OS releases it when the process ends.
_INSTANCE_LOCK = open(LOG_DIR / "adapter.lock", "w")
try:
    fcntl.flock(_INSTANCE_LOCK, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    raise RuntimeError(f"another adapter is already running against {FACTORY_ROOT}") from None
# HEARTBEAT.md is untracked (the adapter rewrites it constantly), so a fresh checkout starts from the template.
if not HEARTBEAT_FILE.exists():
    shutil.copy(FACTORY_ROOT / "HEARTBEAT.template.md", HEARTBEAT_FILE)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("factory.intake")

# ---------------------------------------------------------------------------
# Run state: one JSON file per run, so it survives a restart
# ---------------------------------------------------------------------------

def _meta(run_id: str) -> Path:
    return LOG_DIR / f"{run_id}.meta.json"


def _load(run_id: str) -> dict:
    return json.loads(_meta(run_id).read_text())


def _write_atomic(path: Path, text: str) -> None:
    """Write via a temp file and rename, so a concurrent reader never sees a half-written file."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text)
    tmp.replace(path)


def _read_jsonl(path: Path) -> list[dict]:
    entries = []
    for line in path.read_text().splitlines() if path.exists() else []:
        try:
            entries.append(json.loads(line))
        except ValueError:  # a line still being appended
            pass
    return entries


def _append_jsonl(path: Path, entry: dict) -> None:
    with path.open("a") as f:
        f.write(json.dumps(entry) + "\n")


def _update(run_id: str, /, **fields) -> None:
    run = {**(_load(run_id) if _meta(run_id).exists() else {}), **fields}
    _write_atomic(_meta(run_id), json.dumps(run, indent=2))


def _actions_log(run_id: str) -> Path:
    return LOG_DIR / f"{run_id}.actions.jsonl"


def _steps_log(run_id: str) -> Path:
    return LOG_DIR / f"{run_id}.steps.jsonl"


def _log_action(run_id: str, event: str, **detail) -> None:
    """Append one JSON line to the run's action log. Never raises: a logging failure must never break a run."""
    try:
        _append_jsonl(_actions_log(run_id), {"time": time.time(), "event": event, **detail})
    except Exception:
        log.exception("Failed to log action %s for run %s", event, run_id)


def _actions_summary(run_id: str) -> dict:
    """The count of each event logged for a run, and the name of the last one."""
    events = [event for entry in _read_jsonl(_actions_log(run_id)) if (event := entry.get("event"))]
    return {"counts": dict(Counter(events)), "last": events[-1] if events else None}


# One run at a time, in arrival order: runs share one Claude plan quota and one origin.
RUN_EXECUTOR = ThreadPoolExecutor(max_workers=1)

# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------

def _stamp_alive(stop: threading.Event) -> None:
    while True:
        _set_heartbeat(alive_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        if stop.wait(ALIVE_INTERVAL):
            return


@asynccontextmanager
async def _lifespan(_app):
    stop = threading.Event()
    threading.Thread(target=_stamp_alive, args=(stop,), daemon=True).start()
    yield
    stop.set()


# No schema means no /docs, /redoc or /openapi.json: FastAPI serves the first two only on top of the third.
ALLOWED_HOSTS = ["factory.svensonlabs.dev", "dash.svensonlabs.dev", "localhost", "127.0.0.1"]  # the tunnel config's hostnames, plus local
app = FastAPI(title="Factory Intake", version="1.0.0", openapi_url=None, lifespan=_lifespan)
# Requests arrive through the tunnel (its hostnames) or from this machine. Any other Host is a page whose domain re-resolved to
# 127.0.0.1 (DNS rebinding) trying to read the dashboard from the operator's browser.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

class TriggerPayload(BaseModel):
    task: str
    # Only factory/ branches, so a request can never name main or another branch someone is working on.
    branch: Optional[str] = Field(default=None, pattern=r"^factory/[A-Za-z0-9][A-Za-z0-9._/-]*$")
    # The repo to build for, "owner/name"; omitted means this one. Checked against FACTORY_REPOS in /trigger.
    repo: Optional[str] = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_][A-Za-z0-9._-]{0,99}$")
    # Create `repo` as a new app first. Allowed only under FACTORY_NEW_REPO_OWNER.
    new: bool = False
    # The sprint board issue this build is for, in FACTORY_BOARD_REPO (factory/intake/board.py).
    issue: Optional[int] = Field(default=None, ge=1)
    # An issue in this repo that the run's PR closes when it merges (send.sh --issue), so only for a run on this repo.
    closes: Optional[int] = Field(default=None, ge=1)


# ---------------------------------------------------------------------------
# Capacity
# ---------------------------------------------------------------------------

def _runs() -> list[dict]:
    return [json.loads(meta.read_text()) for meta in LOG_DIR.glob("*.meta.json")]


def _capacity(runs: list[dict]) -> tuple[int, int]:
    """Runs in flight, and runs queued in the last 24 hours: what /trigger enforces and /command/data shows."""
    pending = sum(run.get("status") in IN_FLIGHT for run in runs)
    today = sum(run.get("queued_at", 0) > time.time() - 86400 for run in runs)
    return pending, today


def _check_capacity() -> None:
    """Refuse a new run when too many are in flight or too many arrived today. Run from the event loop with no
    await before the new run is written, so two requests cannot both see room for one."""
    pending, today = _capacity(_runs())
    if pending >= MAX_PENDING or today >= MAX_RUNS_PER_DAY:
        raise HTTPException(status_code=429, detail="Too many runs")


# ---------------------------------------------------------------------------
# Task prompt builder
# ---------------------------------------------------------------------------

TASK_PROMPT_TEMPLATE = (Path(__file__).with_name("task.md")).read_text()

FIX_TASK_TEMPLATE = (Path(__file__).with_name("fix_task.md")).read_text().rstrip("\n")

# Terminal run status -> (HEARTBEAT pipeline_status, qa_gate_status).
OUTCOMES = {
    "completed": ("idle", "pass"),
    "blocked": ("blocked", "blocked"),
    "failed": ("failed", "—"),
    "timeout": ("timeout", "—"),
    "error": ("error", "—"),
}


def _build_prompt(user_task: str, branch: str, run_id: str) -> str:
    return TASK_PROMPT_TEMPLATE.format(user_task=user_task, branch=branch, run_id=run_id)


def _plain_file(workdir: Path, rel: str) -> Optional[Path]:
    """A file the builder left, if it is a plain file inside its checkout: a symlink could point at a host file."""
    path = workdir / rel
    return path if path.is_file() and path.resolve() == workdir.resolve() / rel else None


def _read_note(workdir: Path, name: str) -> str:
    """One of the builder's notes, or "" if it is missing, is not a plain file inside this checkout, or trips gitleaks
    (the PR description is public, like the commits)."""
    path = _plain_file(workdir, f"{NOTES_DIR}/{name}")
    if not path:
        return ""
    return _without_secrets(path.read_text(errors="replace")[:NOTE_LIMIT].strip())


def _without_secrets(text: str) -> str:
    leak = subprocess.run(["gitleaks", "stdin", "--no-banner", "--redact"], input=text, capture_output=True, text=True, timeout=COMMAND_TIMEOUT)
    return "" if leak.returncode else text


def _first_line(text: str) -> str:
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def _restore_notes(workdir: Path, run: dict) -> None:
    """A fix round's fresh clone starts from the notes the last round left, so the builder updates them."""
    for name in NOTES:
        if run.get(name):
            (workdir / NOTES_DIR).mkdir(parents=True, exist_ok=True)
            (workdir / NOTES_DIR / f"{name}.md").write_text(run[name])


def _demote_headings(text: str) -> str:
    """A line inside the task that starts with "#" would otherwise read as one of the PR description's own section
    headings to the gate's extraction (an `awk`/`sed` anchored on "^## Task"/"^## Plan"). GitHub still renders it as
    a heading (CommonMark tolerates up to 3 leading spaces), so this is invisible to a human reading the PR."""
    return re.sub(r"(?m)^#", r" #", text)


def _pr_body(run: dict) -> str:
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
        text = _demote_headings(run["task"]) if name == "task" else run.get(name)
        if text:
            body += f"\n\n## {name.title()}\n\n{text}"
    return body


def _publish_notes(run_id: str, workdir: Path) -> None:
    """Keep what the builder wrote in the run record (a note that was dropped is cleared, so the description never
    shows an older round's) and, once the PR exists, put it in the description before the push, so the gate's run
    for the new head sees it. Round 0's description is written by _run_agent when it opens the PR."""
    _update(run_id, preview=bool(_plain_file(workdir, previews.SCRIPT)), **{name: _read_note(workdir, f"{name}.md") for name in NOTES})
    # A floorplan map the builder drew (onboarding draws one) stays on this machine; floorplan keeps it out of git.
    if map_file := _plain_file(workdir, "floorplan/index.html"):
        shutil.copy(map_file, LOG_DIR / f"{run_id}.map.html")
    run = _load(run_id)
    if run.get("pr_url"):
        _run(GH_BIN, "pr", "edit", run["pr_url"], "--body", _pr_body(run), retry=True)


# ---------------------------------------------------------------------------
# Background worker
# ---------------------------------------------------------------------------

class AgentFailed(Exception):
    def __init__(self, code: int, output: str = ""):
        self.code = code
        self.output = output


class AgentTimedOut(Exception):
    def __init__(self, attempt: int):
        self.attempt = attempt


def _run(*cmd: str, cwd: Path = FACTORY_ROOT, retry: bool = False) -> str:
    """Run a command and return its stdout, or raise RuntimeError. retry=True is only for commands that are safe to
    repeat (reads, fetches, pushing the same commit): a failure whose stderr looks TRANSIENT is tried again after each
    of RETRY_DELAYS. Any other failure, and a hung command, raises at once, so callers keep their own deadlines; a hang
    is reported as an error, never as the agent's timeout."""
    delays = list(RETRY_DELAYS) if retry else []
    while True:
        try:
            result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=COMMAND_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"{' '.join(cmd)}: timed out after {COMMAND_TIMEOUT}s")
        if not result.returncode:
            return result.stdout.strip()
        if not (delays and TRANSIENT.search(result.stderr)):
            raise RuntimeError(f"{' '.join(cmd)}: {result.stderr.strip()}")
        time.sleep(delays.pop(0))


# The code this process runs: a merge only takes effect after a restart, so /health shows whether one is still due.
LOADED_COMMIT = _run("git", "rev-parse", "--short", "HEAD")


def _problems(repo: Optional[str]) -> list[str]:
    return readiness.problems(DOCKER_BIN, GH_BIN, FACTORY_ROOT.parent, MIN_FREE_DISK, READY_TIMEOUT, repo)


@functools.cache
def _home_repo() -> Optional[str]:
    """This repo's own "owner/name", from the checkout's origin; None if origin is not on GitHub."""
    match = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$", _run("git", "remote", "get-url", "origin"))
    return match[1].lower() if match else None


@dataclass(frozen=True)
class Target:
    """What a run builds for, worked out once per run by _target: the repo ("owner/name", None for this one), the
    trusted checkout git runs in for it (fetch, scan, push), and its default branch."""
    repo: Optional[str]
    hub: Path
    base: str

    @property
    def gh(self) -> list[str]:
        """The flag that points a gh command at this repo, empty for this one."""
        return ["--repo", self.repo] if self.repo else []


def _target(repo: Optional[str]) -> Target:
    """This repo's own hub is FACTORY_ROOT. Any other repo gets a clone that only the factory touches, never the
    builder: `--no-checkout`, because only its history and remote are used. The default branch is read from that
    clone's origin/HEAD, set when it was cloned, so a repo that renames its default branch needs its hub deleted."""
    if repo is None:
        return Target(None, FACTORY_ROOT, "main")
    hub = RUNS_DIR / "hubs" / repo.replace("/", "__")
    if not hub.exists():
        # Cloned beside and renamed in, so a restart mid-clone never leaves a half-made hub that fails every later run.
        partial = hub.with_name(hub.name + ".partial")
        hub.parent.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(partial, ignore_errors=True)
        _run("git", "clone", "--quiet", "--no-checkout", REPO_URL.format(repo=repo), str(partial), retry=True)
        partial.rename(hub)
    return Target(repo, hub, _run("git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD", cwd=hub).removeprefix("origin/"))


class Work(NamedTuple):
    """What a run builds in its target, decided once per run by _work: the task, the checks each round's clone gets
    before the sandbox runs anything in it, and whether this is the repo's onboarding."""
    task: str
    scans: tuple[list[str], ...]
    onboarding: bool = False
    fix_rounds: int = MAX_RETRIES


def _work(target: Target, request: str, new: bool = False) -> Work:
    """Three kinds of run. A new app is built spec first (new_app_task.md). A repo the factory has not worked in is
    onboarded first (onboard_task.md, plus the model pass), with the request as context. Otherwise the request is
    built, but not for a repo whose ENV_PROOF does not start with "Status: pass". This repo is always ready."""
    if target.repo is None:
        return Work(request, (SCAN_CMD,))
    if new:
        return Work(NEW_APP_TASK.format(title=_first_line(request)[:60], request=request, review_standard=REVIEW_STANDARD), (SCAN_CMD,), fix_rounds=NEW_WORK_FIX_ROUNDS)
    _run("git", "fetch", "--quiet", "origin", target.base, cwd=target.hub, retry=True)
    if not _run("git", "ls-tree", "--name-only", f"origin/{target.base}", "--", ENV_PROOF, cwd=target.hub):  # no proof yet
        return Work(ONBOARD_TASK.format(request=request, review_standard=REVIEW_STANDARD), (SCAN_CMD, AGENT_CHECK_CMD), onboarding=True, fix_rounds=NEW_WORK_FIX_ROUNDS)
    proof = _run("git", "show", f"origin/{target.base}:{ENV_PROOF}", cwd=target.hub)
    if not proof.startswith("Status: pass"):
        raise RuntimeError(f"{ENV_PROOF} on {target.base} says this repo does not build or test here: {(proof.splitlines() or [''])[0][:200]}")
    if not _run("git", "ls-tree", "--name-only", f"origin/{target.base}", "--", repo_tests.SCRIPT, cwd=target.hub):
        request += f"\n\n{repo_tests.ADD_IT}"  # the tests lane blocks without it, so ask now instead of in a fix round
    return Work(request, (SCAN_CMD,))


def _scan(workdir: Path, target: Target, report, cmd: list[str]) -> str:
    """Stop the build when the scan says so, else return its verdict. Another repo is scanned strictly: anything
    suspicious that the operator has not acknowledged (factory/scan-acks.txt) stops it. This repo's own tree is the
    operator's and every PR to it goes through the gate, so only a malicious finding stops it. The report goes to the
    run's log, and the verdict to the PR description (the factory's statement, not something a repo can verify)."""
    strict = ["--strict"] if target.repo else []
    # The scans read untrusted text and start downloaded tools, so they get no secret but the token the model pass needs.
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "CLAUDE_CODE_OAUTH_TOKEN") or k.startswith(("FACTORY_SCAN_", "AGENT_CHECK_"))}
    done = subprocess.run([*cmd, str(workdir), "--repo", target.repo or _home_repo() or "-", *strict], capture_output=True, text=True, timeout=SCAN_TIMEOUT, env=env)
    report.write(done.stdout)
    verdict, *details = done.stdout.splitlines() or [""]
    if done.returncode not in (0, 1, 2) or not verdict.startswith("scan: "):  # a crash or bad arguments is not a verdict
        raise RuntimeError(f"the scan failed to run: {(done.stderr.strip() or verdict)[-300:]}")
    if done.returncode:
        raise RuntimeError(f"the scan stopped this build ({verdict.removeprefix('scan: ')}). " + "; ".join(l for l in details if not l.startswith("acknowledged"))[:1500]
                           + ("" if done.returncode == 2 else ". To go ahead, acknowledge each id in factory/scan-acks.txt"))
    return verdict.removeprefix("scan: ")


def _seed_skills(workdir: Path, replace: tuple[str, ...] = ()) -> None:
    """Another repo has none of the factory's skills (poteto-mode, ponytail, ...), so the builder gets copies, kept
    out of git's view so `git add -A` never commits them. A skill the repo already has wins, except those named in
    `replace`: a reviewer must run the gate's own skill, not one the repo wrote."""
    exclude = workdir / ".git/info/exclude"
    for rel in (".claude/skills", ".claude/agents"):
        for item in (FACTORY_ROOT / rel).iterdir():
            target = workdir / rel / item.name
            if target.exists() and item.name in replace:
                shutil.rmtree(target) if target.is_dir() and not target.is_symlink() else target.unlink()
            if target.exists():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(item, target) if item.is_dir() else shutil.copy(item, target)
            with exclude.open("a") as f:
                f.write(f"/{rel}/{item.name}\n")


@contextmanager
def _checkout(name: str, branch: str, base: str, target: Target):
    """A private clone for the sandbox, so it never sees the checkout the service runs from."""
    workdir = RUNS_DIR / name
    _run("git", "clone", "--quiet", "--branch", base, _run("git", "remote", "get-url", "origin", cwd=target.hub), str(workdir))
    _run("git", "checkout", "-B", branch, cwd=workdir)
    for key in ("user.name", "user.email"):
        _run("git", "config", key, _run("git", "config", key), cwd=workdir)
    try:
        yield workdir
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


@contextmanager
def _preview_checkout(run: dict):
    """A run's branch as it is on GitHub now."""
    name = f"{run['run_id']}-preview"
    shutil.rmtree(RUNS_DIR / name, ignore_errors=True)  # left by an adapter that was restarted during a preview
    with _checkout(name, "preview", run["branch"], _target(run.get("repo"))) as workdir:
        yield workdir


PREVIEWS = previews.Previews(PREVIEW_CMD, DOCKER_BIN, LOG_DIR / "preview.log", lambda: _capacity(_runs())[0] > 0, _preview_checkout)


def _push(branch: str, workdir: Path, since: str, target: Target) -> str:
    """Push the agent's branch from the target's trusted checkout and return its head. The sandbox holds no GitHub
    credentials, and git run inside the agent's clone would execute whatever hooks and config the agent wrote
    there. The fetch only reads objects from that clone."""
    _run("git", "fetch", "--quiet", "origin", target.base, cwd=target.hub, retry=True)
    # Into a ref this run owns: FETCH_HEAD is shared with every other fetch in the hub, the operator's included.
    ref = f"refs/factory/{branch}"
    _run("git", "fetch", "--quiet", str(workdir), f"+{branch}:{ref}", cwd=target.hub, retry=True)
    head = _run("git", "rev-parse", ref, cwd=target.hub)
    if _run("git", "rev-list", "--count", f"{since}..{head}", cwd=target.hub) == "0":
        raise RuntimeError("agent made no commits")
    # A fix that deletes the work leaves nothing for the gate to object to, so an empty PR is not a pass.
    if not _run("git", "diff", "--name-only", f"origin/{target.base}...{head}", cwd=target.hub):
        raise RuntimeError(f"the branch has no net changes against {target.base}")
    # The repo may be public: a secret in the agent's commits would be published on push, so a finding ends the run here.
    _run("gitleaks", "git", "--no-banner", "--redact", f"--log-opts={since}..{head}", cwd=target.hub)
    _run("git", "push", "origin", f"{head}:refs/heads/{branch}", cwd=target.hub, retry=True)
    _run("git", "update-ref", "-d", ref, cwd=target.hub)  # pushed, so the ref has done its job and need not pin the objects
    return head


def _gate_results(pr_url: str, head: str) -> dict[str, str]:
    """Wait until the PR is at `head` and its required checks have all finished, then return each one's result.
    Until the PR moves to `head`, gh still reports the previous commit's results."""
    deadline = time.time() + CHECKS_TIMEOUT
    while time.time() < deadline:
        if _run(GH_BIN, "pr", "view", pr_url, "--json", "headRefOid", "--jq", ".headRefOid", retry=True) == head:
            try:
                checks = json.loads(_run(GH_BIN, "pr", "checks", pr_url, "--required", "--json", "name,bucket", retry=True))
            except RuntimeError as exc:
                # No checks yet is the one failure that only means keep waiting.
                if "checks reported" not in str(exc):
                    raise
                checks = []
            if checks and all(c["bucket"] != "pending" for c in checks):
                return {c["name"]: "fail" if c["bucket"] in ("fail", "cancel") else "pass" for c in checks}
        time.sleep(CHECKS_POLL)
    raise RuntimeError("timed out waiting for checks")


def _findings(head: str, failed: list[str]) -> tuple[str, list[str]]:
    """The reviewers' text for each failed check (its review artifact from the gate, else its failed run's log), and
    the failed checks whose reviewer itself crashed (its review starts with REVIEW_NOT_RUN)."""
    ci_runs = {r["name"]: r for r in json.loads(_run(GH_BIN, "run", "list", "--commit", head, "--json", "databaseId,name,conclusion", retry=True))}
    parts, not_run = [], []
    with tempfile.TemporaryDirectory() as tmp:
        if ci_runs.get(GATE_WORKFLOW, {}).get("conclusion") == "failure":
            _run(GH_BIN, "run", "download", str(ci_runs[GATE_WORKFLOW]["databaseId"]), "--pattern", REVIEW_ARTIFACT.format(check="*"), "--dir", tmp, retry=True)
        for check in failed:
            review = Path(tmp) / REVIEW_ARTIFACT.format(check=check) / "review.md"
            if review.exists():
                text = review.read_text()
                parts.append(f"### {check}\n{text}")
                if text.startswith(REVIEW_NOT_RUN):
                    not_run.append(check)
            elif check in ci_runs:
                parts.append(f"### {check}\n{_run(GH_BIN, 'run', 'view', str(ci_runs[check]['databaseId']), '--log-failed', retry=True)[-LOG_TAIL:]}")
    return "\n\n".join(parts)[-FINDINGS_LIMIT:] or f"Failed checks: {', '.join(failed)}. No review text was available.", not_run


def _fix_prompt(task: str, findings_history: list[dict], branch: str, run_id: str) -> str:
    # Newest first, so capping the combined text's length by keeping the prefix trims the oldest rounds first.
    rendered = "\n\n".join(f"### Round {h['round']}\n{h['findings']}" for h in reversed(findings_history))
    # Dashes could forge the end of the findings fence, so they are defanged.
    rendered = rendered.replace("---", "- - -")[:FINDINGS_LIMIT]
    return _build_prompt(FIX_TASK_TEMPLATE.format(user_task=task, findings=rendered), branch, run_id)


def _finish(run_id: str, status: str, **fields) -> None:
    run = _load(run_id)
    pr_url = run.get("pr_url")
    reason = fields.get("blocking_reason") or fields.get("error") or (f"exit code {fields['exit_code']}" if "exit_code" in fields else "")
    pipeline, qa_gate = OUTCOMES[status]
    heartbeat = dict(
        pipeline_status=pipeline,
        build_status="ok" if run["status"] == "qa" else status,  # a run that reached QA had built fine
        qa_gate_status=qa_gate,
        blocking_reason=reason or "—",
    )
    if pr_url and status != "completed":
        heartbeat["last_pr_blocked"] = pr_url
    board.finish(GH_BIN, run, status, reason)
    _set_heartbeat(**heartbeat)
    _log_action(run_id, "finished", status=status)
    _update(run_id, status=status, finished_at=time.time(), **fields)  # last, so a poller that sees the final status sees the heartbeat and action log too
    log.info("Run %s %s", run_id, status)


def _sandbox(run_id: str, workdir: Path, prompt: str, timeout: int, log, model: str = "") -> Optional[int]:
    """Run the agent on `workdir` in the sandbox, with `model` if given; its exit code, or None if it passed `timeout`."""
    return sandbox.run([*AGENT_CMD, str(workdir), prompt, str(timeout - 300), *([model] if model else [])], workdir, timeout, log, DOCKER_BIN,
                       env={**os.environ, "FACTORY_STEPS": str(_steps_log(run_id))})


def _run_tests(run_id: str, target: Target, branch: str, head: str, changed: list[str]) -> str:
    """The `tests` lane: the repo's own tests on a fresh clone of the PR, so a pass is not the builder's word."""
    log_path = LOG_DIR / f"{run_id}.log"
    with _checkout(f"{run_id}-tests", "review/tests", branch, target) as workdir, open(log_path, "a") as lf:
        _run("git", "reset", "--quiet", "--hard", head, cwd=workdir)  # the commit the status is posted on
        if not _plain_file(workdir, repo_tests.SCRIPT):
            return repo_tests.MISSING
        lf.write("===== tests =====\n")
        lf.flush()
        start = _log_size(log_path)
        code = sandbox.run([*TEST_CMD, str(workdir), repo_tests.SCRIPT], workdir, repo_tests.TIMEOUT, lf, DOCKER_BIN)
        output = _without_secrets(_log_since(log_path, start)) or "(no output, or withheld because gitleaks found a secret in it)"
        return repo_tests.review(code, output, script_changed=repo_tests.SCRIPT in changed)


def _review(run_id: str, target: Target, branch: str, head: str, pr_url: str) -> tuple[dict[str, str], str, list[str]]:
    """The QA gate for another repo, run here so that repo holds no Claude token (roadmap item 2c; reviews.gate does the
    lanes and their statuses). Each lane reviews in the sandbox, on a clone of the default branch with the PR as the ref
    pr-head and the gate's own skills, as qa-gate.yml does, and with its own model. The sandbox contains the reviewer,
    so it is not limited to read-only tools as in CI. Results go to the PR as the commit status `gate / <lane>`, which
    protect.sh requires, and every review into one PR comment once gitleaks has passed it. Returns what _gate does."""
    changed = _run("git", "diff", "--name-only", f"origin/{target.base}...{head}", cwd=target.hub).splitlines()
    systems = _run("python3", str(Path(__file__).resolve().parents[2] / "factory/qa/route.py"), f"origin/{target.base}...{head}", cwd=target.hub)
    run = _load(run_id)
    plan = run.get("plan") or ""
    task = run.get("task") or ""
    last = run.get("last_gate") or {"head": head, "results": {}, "reviews": {}}  # after a fix, what the gate said before it
    # --no-renames, so a file moved out of a lane's scope still counts as a change in it.
    since = _run("git", "diff", "--name-only", "--no-renames", f"{last['head']}..{head}", cwd=target.hub).splitlines()
    still_passes = [lane.check for lane in reviews.LANES if last["results"].get(lane.check) == "pass" and not reviews.in_scope(lane, since)]

    def run_lane(lane: reviews.Lane) -> Optional[str]:
        last_head, last_review = last["reviews"].get(lane.check, ("", ""))
        if lane is reviews.TESTS:
            return _run_tests(run_id, target, branch, head, changed)
        with _checkout(f"{run_id}-{lane.check}", f"review/{lane.check}", target.base, target) as workdir, \
                open(LOG_DIR / f"{run_id}.log", "a") as lf:
            _run("git", "fetch", "--quiet", "origin", f"{branch}:pr-head", cwd=workdir, retry=True)
            _seed_skills(workdir, replace=reviews.SKILLS)
            lf.write(f"===== review {lane.check} =====\n")
            lf.flush()
            prompt = reviews.prompt(lane, f"origin/{target.base}", plan, systems, task=task, to_file=f"{NOTES_DIR}/{reviews.REVIEW_FILE}",
                                    last_head=last_head, last_review=last_review)
            log_path = LOG_DIR / f"{run_id}.log"
            start = _log_size(log_path)
            code = _sandbox(run_id, workdir, prompt, reviews.LANE_TIMEOUT, lf, model=lane.model)
            if code and _pause_for_usage_limit(_log_since(log_path, start)):
                code = _sandbox(run_id, workdir, prompt, reviews.LANE_TIMEOUT, lf, model=lane.model)  # once, after the reset
            if code is None:
                _log_action(run_id, "review_timed_out", lane=lane.check)
                return None
            return _read_note(workdir, reviews.REVIEW_FILE)  # "" when missing or leaking a secret: no verdict

    def post(lane: reviews.Lane, state: str, description: str) -> None:
        _run(GH_BIN, "api", "-X", "POST", f"repos/{target.repo}/statuses/{head}", "-f", f"context=gate / {lane.check}",
             "-f", f"state={state}", "-f", f"description={description}", retry=True)

    results, texts, not_run = reviews.gate(changed, run_lane, post, still_passes)
    # Each review keeps its own commit: a lane that did not finish this time was last judged at an earlier one.
    finished = {check: (head, text) for check, text in texts.items() if check not in not_run}
    _update(run_id, last_gate={"head": head, "results": results, "reviews": {**last["reviews"], **finished}})
    if texts:
        _run(GH_BIN, "pr", "comment", pr_url, "--body", reviews.comment(texts), retry=True)
    failed = [check for check, result in results.items() if result == "fail"]
    return results, "\n\n".join(f"### {check}\n{texts[check]}" for check in failed)[-FINDINGS_LIMIT:], not_run


def _gate(run_id: str, target: Target, branch: str, head: str, pr_url: str) -> tuple[dict[str, str], str, list[str]]:
    """Each required check's result for `head`, the reviews of those that failed, and those whose reviewer crashed.
    This repo's gate is the qa-gate workflow on GitHub; another repo's runs here (_review)."""
    if target.repo:
        return _review(run_id, target, branch, head, pr_url)
    results = _gate_results(pr_url, head)
    failed = sorted(name for name, result in results.items() if result == "fail")
    return (results, *_findings(head, failed)) if failed else (results, "", [])


def _build(run_id: str, attempt: int, prompt: str, branch: str, since: str, target: Target, scans: tuple[list[str], ...]) -> str:
    """One builder round in a fresh sandbox. Returns the head it pushed, or raises AgentFailed or AgentTimedOut."""
    _update(run_id, status="running", attempt=attempt)
    _log_action(run_id, "round_started", attempt=attempt)
    _set_heartbeat(pipeline_status="running", build_status="building", qa_gate_status="—")
    started = time.time()
    log_path = LOG_DIR / f"{run_id}.log"
    start = _log_size(log_path)
    with _checkout(f"{run_id}-{attempt}", branch, base=target.base if attempt == 0 else branch, target=target) as workdir, \
            open(log_path, "a") as lf:
        lf.write(f"===== attempt {attempt} =====\n")
        lf.flush()
        _update(run_id, scans={Path(cmd[-1]).stem: _scan(workdir, target, lf, cmd) for cmd in scans})
        if target.repo:  # after the scans, so they read only what the repo itself holds
            _seed_skills(workdir)
        _restore_notes(workdir, _load(run_id))
        exit_code = _sandbox(run_id, workdir, prompt, AGENT_TIMEOUT, lf)
        if exit_code is None:
            _log_action(run_id, "round_finished", attempt=attempt, exit_code=None, timed_out=True, seconds=round(time.time() - started, 1))
            raise AgentTimedOut(attempt)
        _log_action(run_id, "round_finished", attempt=attempt, exit_code=exit_code, seconds=round(time.time() - started, 1))
        if exit_code:
            raise AgentFailed(exit_code, output=_log_since(log_path, start))
        _publish_notes(run_id, workdir)
        head = _push(branch, workdir, since, target)
        _log_action(run_id, "pushed", head=head)
        return head


_SLEEP = time.sleep  # swapped by tests, so waiting out a usage-limit pause takes no real time

def _log_size(path: Path) -> int:
    return path.stat().st_size if path.exists() else 0


def _log_since(path: Path, start: int) -> str:
    """The last LOG_TAIL characters of what was written to the log after byte offset `start` (_log_size)."""
    return path.read_bytes()[start:].decode(errors="replace")[-LOG_TAIL:]


def _pause_for_usage_limit(log_tail: str) -> bool:
    """If `log_tail` shows the agent hit its Claude plan's usage limit, wait until it resets and return True; the
    caller then retries once, and that retry does not consume a fix round. HEARTBEAT says "paused" meanwhile, then
    gets back the status it had."""
    paused = usage_limit_wait(log_tail)
    if paused:
        before = _heartbeat_fields().get("pipeline_status", "running")
        _set_heartbeat(pipeline_status=f"paused: usage limit, resumes {paused[1]} UTC")
        _SLEEP(paused[0])
        _set_heartbeat(pipeline_status=before)
    return bool(paused)


def _build_round(run_id: str, attempt: int, prompt: str, branch: str, since: str, target: Target, scans: tuple[list[str], ...]) -> str:
    """One build round, retried once after a usage-limit pause. Any other failure, or a second failure during the
    retry, propagates like a bare `_build` failure."""
    try:
        return _build(run_id, attempt, prompt, branch, since, target, scans)
    except AgentFailed as exc:
        if not _pause_for_usage_limit(exc.output):
            raise
        return _build(run_id, attempt, prompt, branch, since, target, scans)


def _run_agent(run_id: str, branch: str) -> None:
    run = _load(run_id)
    request, repo = run["task"], run.get("repo")
    _update(run_id, started_at=time.time())
    _set_heartbeat(last_run=f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} ({', '.join(filter(None, (run_id, repo)))})", blocking_reason="—")

    log.info("Starting the sandboxed agent for run %s", run_id)
    board.tell(GH_BIN, run, f"Picking up. Factory run {run_id} is building this on {branch}.", blocked=False)

    try:
        # Fail before the build spends plan usage on work that could not be pushed or turned into a PR.
        if problems := _problems(None if run.get("new") else repo or _home_repo()):  # a new app's repo may not exist yet
            return _finish(run_id, "error", error="not ready to build: " + "; ".join(problems))
        PREVIEWS.stop()
        if run.get("new"):
            _run(*CREATE_CMD, run["repo"], NEW_REPO_VISIBILITY)  # create, or finish a creation that stopped part-way
        target = _target(repo)
        work = _work(target, request, new=bool(run.get("new")))
        task = work.task  # what this run builds; for an onboarding run, the request is sent again once its PR merges
        _update(run_id, task=task, request=request, onboarding=work.onboarding, fix_rounds=work.fix_rounds)
        head = _build_round(run_id, 0, _build_prompt(task, branch, run_id), branch, f"origin/{target.base}", target, work.scans)
        body = _pr_body(_load(run_id))
        title = (_first_line(task) or branch)[:72]
        pr_url = _run(GH_BIN, "pr", "create", *target.gh, "--head", branch, "--base", target.base, "--title", title, "--body", body)
        _update(run_id, pr_url=pr_url)
        _log_action(run_id, "pr_opened", url=pr_url)
        board.tell(GH_BIN, run, f"PR open: {pr_url}")
        # Each pass waits on the checks for `head`. The last pass only decides, because no fix rounds are left.
        findings_history = []
        for attempt in range(1, work.fix_rounds + 2):
            _update(run_id, status="qa")
            _set_heartbeat(pipeline_status="qa", build_status="ok", qa_gate_status="waiting")
            results, findings, not_run = _gate(run_id, target, branch, head, pr_url)
            _log_action(run_id, "gate_result", attempt=attempt, checks=results)
            failed = sorted(name for name, result in results.items() if result == "fail")
            if not failed:
                return _finish(run_id, "completed")
            # A reviewer that crashed found nothing to fix, so a fix round would only feed the builder its error text.
            if sorted(not_run) == failed:
                return _finish(run_id, "error", error=f"{', '.join(failed)} could not run its review; rerun the failed checks")
            if attempt > work.fix_rounds:
                return _finish(run_id, "blocked", blocking_reason=f"{', '.join(failed)} still failing after {work.fix_rounds} fix rounds")
            findings_history.append({"round": attempt, "findings": findings})
            head = _build_round(run_id, attempt, _fix_prompt(task, findings_history, branch, run_id), branch, head, target, work.scans)
    except AgentFailed as exc:
        _finish(run_id, "failed", exit_code=exc.code)
    except AgentTimedOut as exc:
        _finish(run_id, "timeout", blocking_reason=f"build round {exc.attempt} passed the {AGENT_TIMEOUT // 60}-minute limit")
    except Exception as exc:
        log.exception("Run %s failed with exception: %s", run_id, exc)
        _finish(run_id, "error", error=str(exc))


HEARTBEAT_LOCK = threading.Lock()  # the run worker and the request handlers both update HEARTBEAT.md


def _set_heartbeat(**fields: str) -> None:
    """Update the HEARTBEAT.md status table in place. /heartbeat serves that table to Grok Bot, so its format stays."""
    try:
        with HEARTBEAT_LOCK:
            text = HEARTBEAT_FILE.read_text()
            for name, value in fields.items():
                value = str(value).replace("|", "/").replace("\n", " ")[:200]
                text, count = re.subn(rf"(\| \*\*{name}\*\* \| ).*?( \|)", lambda m: f"{m[1]}{value}{m[2]}", text, count=1)
                if not count:
                    log.warning("HEARTBEAT.md has no %s row", name)
            _write_atomic(HEARTBEAT_FILE, text)
    except Exception:
        log.exception("Failed to update HEARTBEAT.md")


_recent_rejections: deque = deque()  # times of the 401 and 422 rejections inside REJECTION_WINDOW
_burst_open = False


def _log_rejection(request: Request, reason: str, counts: bool) -> None:
    """Append one line to rejected.jsonl and flag a burst in HEARTBEAT. Never logs the body, signature or timestamp.
    A capacity 429 is logged but does not count toward a burst, since its caller is valid. HEARTBEAT is a tracked file,
    so it is rewritten only when the flag flips. Must not turn a 4xx into a 500.
    shortcut: the count lives in memory, so a restart resets it, and a finished burst clears on the next rejection."""
    global _burst_open
    now = time.time()
    entry = dict(
        time=now,
        reason=reason,
        ip=request.headers.get("CF-Connecting-IP") or (request.client.host if request.client else ""),
        path=request.url.path,
        user_agent=request.headers.get("User-Agent", "")[:100],
    )
    try:
        path = LOG_DIR / "rejected.jsonl"
        if not path.exists() or path.stat().st_size < REJECTION_LOG_MAX:
            _append_jsonl(path, entry)
        if counts:
            _recent_rejections.append(now)
        while _recent_rejections and _recent_rejections[0] <= now - REJECTION_WINDOW:
            _recent_rejections.popleft()
        burst = len(_recent_rejections) >= REJECTION_BURST
        if burst != _burst_open:
            _burst_open = burst
            _set_heartbeat(open_incidents=f"{len(_recent_rejections)} rejected requests in the last hour" if burst else "none")
    except Exception:
        log.exception("Failed to log a rejected request")


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

def _repo_allowed(repo: Optional[str], new: bool) -> bool:
    """A new repo only under NEW_REPO_OWNER, which is off when empty. Any other repo only from the allowlist, and this
    repo (None) always."""
    if new:
        return bool(repo and NEW_REPO_OWNER and repo.split("/")[0] == NEW_REPO_OWNER)
    return repo is None or repo in ALLOWED_REPOS


@app.post("/trigger", status_code=202)
async def trigger(request: Request):
    body = await request.body()

    try:
        auth.authenticate(body, request.headers, WEBHOOK_SECRETS, REPLAY_DIR)
        _check_capacity()
        try:
            payload = TriggerPayload(**json.loads(body))
        except Exception as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        repo = payload.repo.lower() if payload.repo else None
        if repo == _home_repo():
            repo = None
        if not _repo_allowed(repo, payload.new):
            raise HTTPException(status_code=403, detail="repo not allowed")
        if payload.issue and not board.REPO:  # 403 like an unlisted repo: the operator has not allowed this target
            raise HTTPException(status_code=403, detail="no board configured")
        if payload.closes and repo:
            raise HTTPException(status_code=422, detail="closes names an issue in this repo, so it cannot go with another repo")
    except HTTPException as exc:
        # A 422's detail echoes the rejected input, so it is logged as a fixed string.
        _log_rejection(request, "Invalid payload" if exc.status_code == 422 else exc.detail, exc.status_code != 429)
        raise

    run_id = str(uuid.uuid4())[:8]
    branch = payload.branch or f"factory/{run_id}"
    _update(run_id, run_id=run_id, status="queued", branch=branch, task=payload.task, queued_at=time.time(), repo=repo, new=payload.new, issue=payload.issue, closes=payload.closes)
    _log_action(run_id, "queued")

    log.info("Queued run %s: branch=%s", run_id, branch)
    RUN_EXECUTOR.submit(_run_agent, run_id, branch)

    return JSONResponse(
        status_code=202,
        content={"run_id": run_id, "branch": branch, "status": "queued"},
    )


@app.get("/status/{run_id}")
async def status(run_id: str):
    if not _meta(run_id).exists():
        raise HTTPException(status_code=404, detail="Run not found")
    return {**_load(run_id), "actions": _actions_summary(run_id)}


@app.get("/health")
def health():
    # Liveness first: the beacon and the watchdog read only the 200. pending lets restart.sh check for in-flight
    # runs without /command/data's gh calls, and is null rather than a 500 if a run record cannot be read.
    try:
        pending = _capacity(_runs())[0]
    except (OSError, ValueError):
        pending = None
    return {"status": "ok", "pending": pending, "commit": LOADED_COMMIT}


@app.get("/ready")
def ready():
    """Readiness, as opposed to /health's liveness: the beacon stamps only while this is 200, so the watchdog alerts
    when the factory is up but cannot deliver."""
    if problems := _problems(_home_repo()):
        return JSONResponse(status_code=503, content={"ready": False, "problems": problems})
    return {"ready": True}


def _heartbeat_fields() -> dict[str, str]:
    """Reads under the same lock _set_heartbeat writes under, so no reader sees a half-written table."""
    with HEARTBEAT_LOCK:
        text = HEARTBEAT_FILE.read_text()
    return dict(re.findall(r"\| \*\*(\w+)\*\* \| (.*?) \|", text))


@app.get("/heartbeat")
async def heartbeat():
    """HEARTBEAT.md's status table as JSON, field name to current value. Grok Bot polls this to watch factory health."""
    return _heartbeat_fields()


@app.get("/command")
async def command():
    return HTMLResponse(dashboard.page())


@app.get("/")
async def root():
    return RedirectResponse("/command")


@app.get("/command/data")
def command_data():
    """Everything the dashboard shows. A plain def, so FastAPI runs it in a worker thread and gh never blocks the loop."""
    runs = sorted(_runs(), key=lambda run: run.get("queued_at", 0), reverse=True)
    pending, today = _capacity(runs)
    shown = next((run["run_id"] for run in runs if run.get("status") in ("running", "qa")), None)
    return {
        "now": time.time(),
        "runs": dashboard.run_rows(runs, functools.partial(_run, GH_BIN)),
        "feed": dashboard.feed(_read_jsonl(_steps_log(shown))) if shown else None,
        "heartbeat": _heartbeat_fields(),
        "rejections": dashboard.rejection_counts(_read_jsonl(LOG_DIR / "rejected.jsonl")),
        "limits": {
            "max_pending": MAX_PENDING, "max_runs_per_day": MAX_RUNS_PER_DAY, "max_retries": MAX_RETRIES,
            "pending": pending, "runs_24h": today,
        },
    }


app.include_router(previews.routes(PREVIEWS, lambda run_id: _load(run_id) if _meta(run_id).exists() else None))


def _recover() -> None:
    """A restart kills the worker thread, so close out any run still in flight, and prune finished runs older than
    RUN_RETENTION_DAYS (by finished_at, else the file's mtime), along with every other "<run_id>.*" file (log, action log,
    map). The globs match only files directly under LOG_DIR, so rejected.jsonl, the replay dir and the archive are
    untouched."""
    cutoff = time.time() - RUN_RETENTION_DAYS * 86400
    for meta in LOG_DIR.glob("*.meta.json"):
        run_id = meta.name.removesuffix(".meta.json")
        run = _load(run_id)
        if run.get("status") in IN_FLIGHT:
            _finish(run_id, "error", error="the service restarted during the run")
        elif run.get("finished_at", meta.stat().st_mtime) < cutoff:
            for path in LOG_DIR.glob(f"{run_id}.*"):
                path.unlink(missing_ok=True)


_recover()
