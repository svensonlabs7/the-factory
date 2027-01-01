"""What the gate's `tests` lane says about another repo's own tests. The adapter runs them (factory/build/run_tests.sh);
this turns the result into a review ending PASS or BLOCK, like the other lanes, so reviews.gate treats them alike."""
import os
import re
from pathlib import Path
from typing import Optional

from factory.intake.reviews import REVIEW_NOT_RUN

SCRIPT = ".factory/test.sh"
TIMEOUT = 900  # seconds, install included
MISSING = (f"This repo has no {SCRIPT}, so nothing proves its tests pass. Add it: a bash script, run from the repo's root, "
           "that installs the dependencies, builds, and runs every test, and exits non-zero when any step fails "
           "(start it with `set -euo pipefail`).\n\n**BLOCK**")

# Folders a framework serves to browsers that may hold no index.html. Any other served folder is found by its index.html.
SERVED = (".next/static", ".output/public", ".svelte-kit/output/client", "build/client", "dist/client")
SOURCE_TEXT = re.compile(rb'"sourcesContent"\s*:\s*\[\s*(?:(?:null|"")\s*,\s*)*"[^"]')
MAP_LIMIT = 50_000_000  # bytes: the build is untrusted, so never load a file of any size


def source_maps(workdir: Path) -> list[str]:
    """The JavaScript source maps a build left in folders served to browsers that hold the original source code. The
    repo's root is not counted as served: Vite keeps its index.html there, beside server code no browser can fetch."""
    found, served = [], set()
    for folder, dirs, names in os.walk(workdir):  # parents first, and links to folders are not followed
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules")]
        here = Path(folder)
        rel = here.relative_to(workdir).as_posix()
        if rel == ".":
            continue
        if not (here.parent in served or "index.html" in names or f"/{rel}".endswith(tuple(f"/{s}" for s in SERVED))):
            continue
        served.add(here)
        for name in names:
            path = here / name
            if name.endswith((".js.map", ".mjs.map")) and path.is_file() and not path.is_symlink() and path.stat().st_size <= MAP_LIMIT \
                    and SOURCE_TEXT.search(path.read_bytes()):
                found.append(f"{rel}/{name}")
    return sorted(found)


def review(code: Optional[int], output: str, script_changed: bool, maps: list[str] = []) -> str:
    """`code` is run_tests.sh's exit code, or None when it passed TIMEOUT. `maps` is what source_maps found."""
    if code not in (0, 1, None):
        return f"{REVIEW_NOT_RUN}: the sandbox could not run the tests (exit code {code}). Rerun the run."
    said = {0: "passed", 1: "failed", None: f"did not finish in {TIMEOUT // 60} minutes"}[code]
    text = f"`{SCRIPT}` {said} in a fresh sandbox."
    if script_changed:
        text += f" This PR changes `{SCRIPT}` itself, so check that it still runs every test."
    if maps:
        listed = "\n".join("- " + re.sub(r"[^\w./@+-]", "?", m) for m in maps[:10])  # the PR names these files: no markdown
        text += (f"\n\nThe web build ships {len(maps)} source map(s) holding the original source code, so anyone who opens the app "
                 f"can read it. Turn source maps off for production builds, or delete them after the build:\n{listed}")
    return f"{text}\n\n~~~~\n{output.strip().replace('~~~~', '')}\n~~~~\n\n**{'BLOCK' if code or code is None or maps else 'PASS'}**"
