"""Reading a failed build's log for the Claude plan's usage limit. A build that fails because the agent hit it is
paused and retried once instead of failing the run (webhook_adapter._build_round). The wait is the reset time the log
gives if it parses one, else USAGE_LIMIT_DEFAULT_WAIT, capped at USAGE_LIMIT_MAX_WAIT."""
import datetime as dt
import re
from typing import Optional

USAGE_LIMIT_DEFAULT_WAIT = 1800
USAGE_LIMIT_MAX_WAIT = 5 * 3600
USAGE_LIMIT_RE = re.compile(r"session limit|usage limit", re.IGNORECASE)
RESET_TIME_RE = re.compile(r"resets?\s+(\d{1,2})(?::(\d{2}))?\s*([ap]m)\s*\(utc\)", re.IGNORECASE)  # "3pm" or "5:40am"


def usage_limit_wait(log_tail: str, now: Optional[dt.datetime] = None) -> Optional[tuple[float, str]]:
    """None unless `log_tail` shows the agent hit its Claude plan's usage limit. Else the seconds to wait and
    the resume time ("HH:MM") in UTC: the log's own reset time if it parses one, else USAGE_LIMIT_DEFAULT_WAIT,
    both capped at USAGE_LIMIT_MAX_WAIT."""
    if not USAGE_LIMIT_RE.search(log_tail):
        return None
    now = now or dt.datetime.now(dt.timezone.utc)
    wait: float = USAGE_LIMIT_DEFAULT_WAIT
    match = RESET_TIME_RE.search(log_tail)
    if match:
        hour, minute, meridiem = int(match[1]) % 12, int(match[2] or 0), match[3].lower()
        reset = now.replace(hour=hour + (12 if meridiem == "pm" else 0), minute=minute, second=0, microsecond=0)
        if reset <= now:
            reset += dt.timedelta(days=1)
        wait = (reset - now).total_seconds()
    wait = min(wait, USAGE_LIMIT_MAX_WAIT)
    return wait, (now + dt.timedelta(seconds=wait)).strftime("%H:%M")
