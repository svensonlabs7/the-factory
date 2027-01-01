"""What the operations dashboard (/command/data) shows about each PR and about rejected requests. The adapter passes in
how to call gh and the rejection log's entries, so this module reads no configuration of its own."""
import base64
import json
import logging
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Optional

RUN_FIELDS = ("run_id", "status", "attempt", "fix_rounds", "branch", "repo", "pr_url", "queued_at", "started_at", "finished_at", "blocking_reason", "error", "preview", "recommended")
PR_CACHE_TTL = 60  # seconds an open PR's state is reused; a merged or closed PR never changes, so it is kept for good
_pr_cache: dict[str, tuple[float, dict]] = {}
FEED_STEPS = 40  # the newest tool calls the dashboard lists
log = logging.getLogger("factory.intake")


def page() -> str:
    """command.html with its sky/ images inlined, because the tunnel routes only /command and /command/data."""
    here = Path(__file__).parent
    return re.sub(r"sky/[\w-]+\.webp", lambda image: "data:image/webp;base64," + base64.b64encode((here / image[0]).read_bytes()).decode(),
                  (here / "command.html").read_text())


def check_result(check: dict) -> str:
    # A check run reports `conclusion` (empty until it finishes), a commit status reports `state`.
    result = check.get("conclusion") or check.get("state") or ""
    if result in ("SUCCESS", "NEUTRAL", "SKIPPED"):
        return "pass"
    return "pending" if result in ("", "PENDING", "EXPECTED") else "fail"


def pr_state(url: str, gh: Callable[..., str]) -> Optional[dict]:
    """The PR's state and its checks, from one gh call. None if gh fails, so one bad PR cannot sink the dashboard."""
    cached = _pr_cache.get(url)
    if cached and (cached[1]["state"] != "OPEN" or time.time() - cached[0] < PR_CACHE_TTL):
        return cached[1]
    try:
        view = json.loads(gh("pr", "view", url, "--json", "state,statusCheckRollup"))
        pr = {"state": view["state"], "checks": [
            {"name": c.get("name") or c.get("context"), "result": check_result(c)} for c in view["statusCheckRollup"]
        ]}
    except Exception as exc:
        log.warning("gh pr view %s failed: %s", url, exc)
        return None
    _pr_cache[url] = (time.time(), pr)
    return pr


def run_rows(runs: list[dict], gh: Callable[..., str]) -> list[dict]:
    """Each run as the dashboard lists it, with its PR's state."""
    urls = {run["pr_url"] for run in runs if run.get("pr_url")}
    # Parallel, because after a restart the cache is empty and every PR needs its own gh call.
    with ThreadPoolExecutor(max_workers=8) as pool:
        prs = dict(zip(urls, pool.map(lambda url: pr_state(url, gh), urls)))
    return [{**{key: run.get(key) for key in RUN_FIELDS}, "task": run.get("task", "")[:140], "pr": prs.get(run.get("pr_url"))} for run in runs]


def feed(entries: list[dict]) -> dict:
    """The live run's newest tool calls, oldest first, and the lines it has added and removed in each file. A call is
    logged when it starts and when it ends, so the later entry updates the earlier one and keeps its start time."""
    calls: dict[str, dict] = {}
    for entry in entries:
        calls[entry["id"]] = {**entry, "time": calls.get(entry["id"], entry)["time"]}
    files: dict[str, list[int]] = {}
    for call in calls.values():
        if call.get("path") and call["status"] == "completed" and not call["path"].startswith(".git/"):  # the builder's notes
            total = files.setdefault(call["path"], [0, 0])
            total[0] += call["added"]
            total[1] += call["removed"]
    return {"steps": list(calls.values())[-FEED_STEPS:], "files": files}


def rejection_counts(entries: list[dict]) -> dict:
    now = time.time()
    day = [e for e in entries if e["time"] > now - 86400]
    return {"last_24h": dict(Counter(e["reason"] for e in day)), "last_hour": sum(e["time"] > now - 3600 for e in day)}
