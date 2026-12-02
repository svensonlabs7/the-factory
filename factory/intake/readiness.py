"""What would stop a run from shipping right now, checked before each build and by /ready. The adapter passes in the
tools and limits, so this module reads no configuration of its own. The egress proxy is not here: egress.sh recreates
it and proves it at the start of every build."""
import os
import shutil
import subprocess
from pathlib import Path


def problems(docker_bin: str, gh_bin: str, disk_path: Path, min_free: int, timeout: int) -> list[str]:
    found = []
    for name, cmd in (("docker", [docker_bin, "info"]), ("gh", [gh_bin, "auth", "status"])):
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            found.append(f"{name}: {exc}")
            continue
        if result.returncode:
            found.append(f"{name}: {(result.stderr or result.stdout).strip()[-300:]}")
    if not os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
        found.append("CLAUDE_CODE_OAUTH_TOKEN is not set (.env)")
    free = shutil.disk_usage(disk_path).free
    if free < min_free:
        found.append(f"disk: {free // 2**30} GiB free, a run needs {min_free // 2**30}")
    return found
