"""What the operations dashboard (/command/data) shows about each PR and about rejected requests. The adapter passes in
how to call gh and the rejection log's entries, so this module reads no configuration of its own."""
import json
import logging
import time
from collections import Counter
from typing import Callable, Optional

PR_CACHE_TTL = 60  # seconds an open PR's state is reused; a merged or closed PR never changes, so it is kept for good
_pr_cache: dict[str, tuple[float, dict]] = {}
log = logging.getLogger("factory.intake")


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


def rejection_counts(entries: list[dict]) -> dict:
    now = time.time()
    day = [e for e in entries if e["time"] > now - 86400]
    return {"last_24h": dict(Counter(e["reason"] for e in day)), "last_hour": sum(e["time"] > now - 3600 for e in day)}
