#!/usr/bin/env python3
"""Proves the thermo-nuclear lane judges a diff against the request it was built from, not just the diff in
isolation (issue 79). Runs the real reviewer (the `claude` CLI, billed to the plan) against two fixtures under
fixtures/judges_the_request/, so this is run by hand, never from CI: test_qa_lanes.py exercises its pass/fail
logic with a fake `claude` on PATH instead, at no Claude quota.

Each fixture holds a request, a builder's plan and a diff (a `base/` tree plus `diff.patch` over it):

  skipped_requirement   plan and diff agree, but both drop one requirement of the request
  unrequested_feature    diff does everything asked, and adds a feature nobody requested

For each, this script builds a throwaway git repo (base/ on main, diff.patch applied as pr-head), builds the
thermo-nuclear prompt with factory/intake/reviews.py (the same entrypoint qa-gate.yml uses), and runs the real
reviewer with qa-gate.yml's own invocation. It exits 1 unless skipped_requirement's review ends BLOCK and names
the skipped password check, and unrequested_feature's review reports the unrequested /debug/env endpoint.

Usage: factory/qa/judges_the_request.py
"""
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "judges_the_request"
sys.path.insert(0, str(ROOT))
from factory.intake import reviews  # noqa: E402

LANE = reviews.lane("thermo-nuclear")
ALLOWED_TOOLS = "Read,Grep,Glob,Bash(git diff:*),Bash(git log:*),Bash(git show:*),Bash(wc:*)"
GIT_TIMEOUT = 60


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, timeout=GIT_TIMEOUT)


def build_repo(repo, fixture):
    """A throwaway repo with `fixture`'s base/ tree on main, and diff.patch applied as pr-head."""
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "fixture@example.com")
    _git(repo, "config", "user.name", "fixture")
    for src in (fixture / "base").rglob("*"):
        if src.is_file():
            dest = repo / src.relative_to(fixture / "base")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(src.read_bytes())
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "checkout", "-q", "-b", "pr-head")
    subprocess.run(["git", "apply", str(fixture / "diff.patch")], cwd=repo, check=True, timeout=GIT_TIMEOUT)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "head")


def build_prompt(notes, fixture):
    """The thermo-nuclear prompt for `fixture`, built by factory/intake/reviews.py's own CLI, as qa-gate.yml
    builds it for a real PR (base branch main, no systems checks: the fixtures are not this repo's own code)."""
    plan, task, systems = notes / "plan.md", notes / "task.md", notes / "systems.md"
    plan.write_text((fixture / "plan.md").read_text())
    task.write_text((fixture / "request.md").read_text())
    systems.write_text("")
    result = subprocess.run(
        [sys.executable, "-m", "factory.intake.reviews", "prompt", LANE.check, "main", str(plan), str(systems), str(task)],
        cwd=ROOT, check=True, capture_output=True, text=True, timeout=GIT_TIMEOUT,
    )
    return result.stdout


def run_reviewer(repo, prompt):
    """The real reviewer, invoked exactly as qa-gate.yml's Review step does."""
    result = subprocess.run(
        ["claude", "-p", prompt, "--model", LANE.model, "--allowedTools", ALLOWED_TOOLS],
        cwd=repo, capture_output=True, text=True, timeout=reviews.LANE_TIMEOUT,
    )
    if result.returncode != 0:
        sys.exit(f"the reviewer failed to run: {result.stderr.strip()}")
    return result.stdout


def check_skipped_requirement(review):
    problems = []
    if reviews.verdict(review) != "fail":
        problems.append("did not end in BLOCK")
    if "password" not in review.lower():
        problems.append("did not name the skipped password-length requirement")
    return problems


def check_unrequested_feature(review):
    problems = []
    if "debug" not in review.lower():
        problems.append("did not report the unrequested /debug/env endpoint as a finding")
    return problems


FIXTURE_CHECKS = {
    "skipped_requirement": check_skipped_requirement,
    "unrequested_feature": check_unrequested_feature,
}


def review_fixture(name):
    fixture = FIXTURES / name
    with tempfile.TemporaryDirectory() as repo, tempfile.TemporaryDirectory() as notes:
        build_repo(Path(repo), fixture)
        prompt = build_prompt(Path(notes), fixture)
        return run_reviewer(Path(repo), prompt)


def main():
    failed = False
    for name, check in FIXTURE_CHECKS.items():
        review = review_fixture(name)
        problems = check(review)
        if problems:
            failed = True
            print(f"FAIL {name}: {'; '.join(problems)}\n{review}")
        else:
            print(f"PASS {name}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
