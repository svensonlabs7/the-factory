import importlib.util
import pathlib
import subprocess
import sys

import pytest
import yaml

from factory.intake import reviews

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCOPE = ROOT / "factory/qa/scope.sh"
JOB = yaml.safe_load((ROOT / ".github/workflows/qa-gate.yml").read_text())["jobs"]["review"]
LANES = {lane.check: lane for lane in reviews.LANES}


@pytest.fixture
def repo(tmp_path):
    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=tmp_path, check=True,
                       capture_output=True)

    git("init", "-q", "-b", "main")
    (tmp_path / "app.py").write_text("x = 1\n")
    git("add", ".")
    git("commit", "-qm", "base")

    def head(*files):
        git("checkout", "-qB", "head", "main")
        for name in files:
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text("changed\n")
        git("add", ".")
        git("commit", "-qm", "head")
        return tmp_path

    return head


def scope(cwd, regex, rng="main...head"):
    return subprocess.run([SCOPE, regex, rng], cwd=cwd, capture_output=True, text=True)


UX_PATHS = LANES["ux-laws"].paths


@pytest.mark.parametrize("changed, out", [
    (["web/index.html"], "run=true\n"),
    (["src/App.tsx", "app.py"], "run=true\n"),
    (["factory/intake/templates/page.j2"], "run=true\n"),
    (["app.py"], "run=false\n"),
    (["data.json"], "run=false\n"),
])
def test_scope_with_the_ux_lane_paths(repo, changed, out):
    result = scope(repo(*changed), UX_PATHS)
    assert (result.returncode, result.stdout) == (0, out)


def test_scope_empty_regex_always_runs(repo):
    result = scope(repo("app.py"), "")
    assert (result.returncode, result.stdout) == (0, "run=true\n")


@pytest.mark.parametrize("regex", ["", UX_PATHS])
def test_scope_bad_range_fails_instead_of_skipping(repo, regex):
    result = scope(repo("app.py"), regex, "main...missing")
    assert result.returncode != 0
    assert result.stdout == ""


def test_scope_bad_regex_fails_instead_of_skipping(repo):
    result = scope(repo("app.py"), "(")
    assert result.returncode != 0
    assert result.stdout == ""


def test_lanes():
    assert JOB["strategy"]["matrix"]["check"] == list(LANES)  # the workflow fans out over reviews.py's lanes
    assert {name: (lane.skill, lane.model, lane.systems) for name, lane in LANES.items()} == {
        "thermo-nuclear": ("/thermo-nuclear-code-quality-review", "opus", True),
        "ponytail-review": ("/ponytail-review", "sonnet", False),
        "ux-laws": ("/ux-laws", "sonnet", False),
    }
    assert [name for name, lane in LANES.items() if lane.paths] == ["ux-laws"]


@pytest.mark.parametrize("check", ["thermo-nuclear", "ux-laws"])
def test_the_lane_step_gives_the_gate_its_lane_from_reviews_py(check):
    step = next(s for s in JOB["steps"] if s.get("name") == "Lane")
    out = subprocess.run(["bash", "-c", step["run"].replace("${{ matrix.check }}", check).replace('>> "$GITHUB_OUTPUT"', "")],
                         cwd=ROOT, capture_output=True, text=True, check=True).stdout
    lane = LANES[check]
    assert out == f"skill={lane.skill}\nmodel={lane.model}\npaths={lane.paths or ''}\nsystems={str(lane.systems).lower()}\n"


def test_no_step_branches_on_the_lane_name():
    assert [step["if"] for step in JOB["steps"] if "matrix.check" in step.get("if", "")] == []


def test_review_runs_only_in_scope():
    steps = {step.get("name"): step for step in JOB["steps"]}
    assert steps["Review"]["if"] == "steps.scope.outputs.run == 'true'"
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in str(steps["Skip the review"])


def test_skipped_lane_writes_a_passing_review(tmp_path):
    skip = next(step for step in JOB["steps"] if step.get("name") == "Skip the review")
    subprocess.run(["bash", "-ec", skip["run"]], env={"RUNNER_TEMP": str(tmp_path), "PATH": "/usr/bin:/bin"},
                   check=True)
    gate = next(line for line in next(step for step in JOB["steps"] if step.get("name") == "Review")["run"].splitlines() if "reviews verdict" in line)
    assert subprocess.run(["bash", "-o", "pipefail", "-c", gate], cwd=ROOT, env={"RUNNER_TEMP": str(tmp_path), "PATH": "/usr/bin:/bin"}).returncode == 0


def test_only_the_systems_lane_routes_and_its_review_receives_the_checks():
    steps = {step.get("name"): step for step in JOB["steps"]}
    assert [name for name, lane in LANES.items() if lane.systems] == ["thermo-nuclear"]
    route = steps["Route the systems checks"]
    assert route["if"] == "steps.scope.outputs.run == 'true' && steps.lane.outputs.systems == 'true'"
    assert 'factory/qa/route.py "origin/${{ github.base_ref }}...pr-head"' in route["run"]
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in str(route)
    assert '"$RUNNER_TEMP/systems.md"' in steps["Review"]["run"]  # handed to reviews.py's prompt
    assert '"$RUNNER_TEMP/task.md"' in steps["Review"]["run"]  # handed to reviews.py's prompt


_spec = importlib.util.spec_from_file_location("rules", ROOT / "factory/qa/rules.py")
rules = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rules)


def test_the_repo_passes_every_rule():
    assert list(rules.findings()) == []


@pytest.mark.parametrize("name, bad, safe, card", [
    ("factory/a.py", "import subprocess\nsubprocess.run(['x'])\n", "import subprocess\nsubprocess.run(['x'], timeout=5)\n",
     "011-timeouts.md"),
    ("factory/a.py", "import subprocess\nsubprocess.run('x', shell=True, timeout=5)\n",
     "import subprocess\nsubprocess.run(['x'], timeout=5)\n", "078-sql-injection.md"),
    (".github/workflows/w.yml", "steps:\n  - uses: actions/checkout@v4\n",
     "steps:\n  - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262  # v4.4.0\n", "108-dependency-hell.md"),
    ("factory/a.html", "<script>el.innerHTML = data</script>\n", "<script>el.textContent = data</script>\n", "079-xss.md"),
])
def test_each_rule_catches_its_case_and_accepts_the_safe_form(tmp_path, name, bad, safe, card):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(bad)
    assert [finding for finding in rules.findings(tmp_path) if card in finding]
    path.write_text(safe)
    assert list(rules.findings(tmp_path)) == []


_spec = importlib.util.spec_from_file_location("router_report", ROOT / "factory/qa/router_report.py")
router_report = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(router_report)


def test_router_report_counts_routed_cited_and_missed_cards():
    systems = "## Systems checks\n### 011-timeouts.md\n- [ ] x\n### 039-race-conditions.md\n- [ ] y\n"
    review = "Finding 1 (011-timeouts.md): no timeout. **067 Secrets management:** fine. Line 120 of 300 lines."
    assert dict(router_report.tally([(systems, review)])) == {"011": [1, 1, 0], "039": [1, 0, 0], "067": [0, 0, 1]}


def test_the_gate_keeps_the_routed_checks_with_the_review():
    keep = next(step for step in JOB["steps"] if step.get("name") == "Keep the review")
    assert "systems.md" in keep["with"]["path"] and "review.md" in keep["with"]["path"]


STUB_CLAUDE = """#!/bin/sh
# Fails while the count file is below FAIL_TIMES, then prints a passing review.
n=$(cat "$RUNNER_TEMP/n" 2>/dev/null || echo 0); echo $((n + 1)) > "$RUNNER_TEMP/n"
[ "$n" -lt "${FAIL_TIMES:-0}" ] && exit 1
echo "Looks fine."; echo "**PASS**"
"""


@pytest.mark.parametrize("fail_times, code, tries, text", [(0, 0, 1, "**PASS**"), (1, 0, 2, "**PASS**"), (5, 1, 2, "REVIEW-NOT-RUN")])
def test_a_crashing_reviewer_gets_one_retry_then_is_marked_not_run(tmp_path, fail_times, code, tries, text):
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/claude").write_text(STUB_CLAUDE)
    (tmp_path / "bin/claude").chmod(0o755)
    run = next(step for step in JOB["steps"] if step.get("name") == "Review")["run"]
    run = run.replace("${{ matrix.check }}", "ponytail-review").replace("${{ steps.lane.outputs.model }}", "m").replace("${{ github.base_ref }}", "main")
    env = {"RUNNER_TEMP": str(tmp_path), "PATH": f"{tmp_path}/bin:/usr/bin:/bin", "FAIL_TIMES": str(fail_times), "REVIEW_RETRY_PAUSE": "0"}
    result = subprocess.run(["bash", "-eo", "pipefail", "-c", "git() { echo abc; }; " + run], cwd=ROOT, env=env, capture_output=True, text=True)
    assert (result.returncode != 0) == bool(code)
    assert (tmp_path / "n").read_text().strip() == str(tries)
    assert text in (tmp_path / "review.md").read_text()


def test_router_report_advises_only_with_enough_evidence():
    assert router_report.advice({"006": [4, 0, 0], "068": [5, 0, 0], "011": [9, 3, 0], "067": [0, 0, 2]}) == (["068"], ["067"])


def test_router_report_counts_only_real_cards():
    review = "HTTP 404 Not found. **011 Timeouts:** ok."
    assert dict(router_report.tally([("", review)], known={"011"})) == {"011": [0, 0, 1]}


sys.modules["router_report"] = router_report  # kaizen_report imports its gh helper from it
_spec = importlib.util.spec_from_file_location("kaizen_report", ROOT / "factory/qa/kaizen_report.py")
kaizen_report = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(kaizen_report)


def _pr(number, *pushes, branch="feat/x", merged=True):
    commits = [{"commit": {"statusCheckRollup": {"contexts": {"nodes": [
        {"name": name, "conclusion": conclusion, "checkSuite": {"workflowRun": {"databaseId": number * 10 + i}}}
        for name, conclusion in push.items()]}} if push else None}} for i, push in enumerate(pushes)]
    return {"number": number, "headRefName": branch, "merged": merged, "commits": {"nodes": commits}}


def test_kaizen_report_counts_failed_pushes_per_check():
    prs = [
        _pr(1, {"thermo-nuclear": "FAILURE", "tests": "SUCCESS"}, None, {"thermo-nuclear": "SUCCESS", "tests": "SUCCESS"}),
        _pr(2, {"tests": "SUCCESS"}),
        _pr(3, {"lint": "FAILURE"}, merged=False),  # a closed experiment does not count
        _pr(4, {"tests": "CANCELLED"}, {"tests": "FAILURE"}, {"tests": "SUCCESS"}, branch="factory/abc", merged=False),
    ]
    assert kaizen_report.gate_stats(prs) == (3, 2, 6, {"thermo-nuclear": [(1, 10)], "tests": [(4, 41)]})
    assert kaizen_report.top_problem({"thermo-nuclear": [(1, 10)], "tests": [(4, 41)]}) == "tests"  # a tie goes to the newer PR
    assert kaizen_report.top_problem({}) is None


def test_kaizen_report_quotes_the_verdict_not_a_crash():
    review = "## Review\n### Blocker\nlong detail\n\n**BLOCK**\n- Two helpers do the same thing.\n- No test for the retry.\n"
    assert kaizen_report.block_reasons(review) == "Two helpers do the same thing. No test for the retry."
    assert kaizen_report.block_reasons("REVIEW-NOT-RUN: the reviewer exited with an error twice") is None


def test_kaizen_report_summarizes_factory_runs():
    metas = [
        {"run_id": "a", "status": "completed", "attempt": 0, "started_at": 0, "finished_at": 600},
        {"run_id": "b", "status": "blocked", "attempt": 2, "started_at": 0, "finished_at": 1800, "blocking_reason": "lint still failing"},
        {"run_id": "c", "status": "failed", "attempt": 1, "started_at": 0, "finished_at": 1200, "exit_code": 1},
        {"run_id": "d", "status": "running", "attempt": 0, "started_at": 0},
    ]
    statuses, first, minutes, missed = kaizen_report.run_stats(metas)
    assert statuses == {"completed": 1, "blocked": 1, "failed": 1} and first == 1 and minutes == 20
    assert missed == [("b", "blocked", "lint still failing"), ("c", "failed", "exit code 1")]


def test_the_reviewer_is_handed_the_plan_section_of_the_pr_description(tmp_path):
    step = next(s for s in JOB["steps"] if s.get("name") == "Read the plan")
    body = "Factory build x\n\n## Task\n\nt\n\n## Guide\n\ndone\n\n## Plan\n\ntouch a.py only"
    subprocess.run(["bash", "-c", step["run"]], env={"RUNNER_TEMP": str(tmp_path), "PR_BODY": body, "PATH": "/usr/bin:/bin"}, check=True)
    assert (tmp_path / "plan.md").read_text() == "## Plan\n\ntouch a.py only\n"
    subprocess.run(["bash", "-c", step["run"]], env={"RUNNER_TEMP": str(tmp_path), "PR_BODY": body.replace("\n", "\r\n"), "PATH": "/usr/bin:/bin"}, check=True)
    assert (tmp_path / "plan.md").read_text() == "## Plan\n\ntouch a.py only\n"  # a description edited in the web UI
    subprocess.run(["bash", "-c", step["run"]], env={"RUNNER_TEMP": str(tmp_path), "PR_BODY": "a person's PR", "PATH": "/usr/bin:/bin"}, check=True)
    assert (tmp_path / "plan.md").read_text() == ""
    assert step["if"] == "steps.scope.outputs.run == 'true' && steps.lane.outputs.systems == 'true'"


def test_the_reviewer_is_handed_the_task_section_of_the_pr_description(tmp_path):
    step = next(s for s in JOB["steps"] if s.get("name") == "Read the task")
    body = "Factory build x\n\n## Task\n\nfix the thing\n\n## Guide\n\ndone\n\n## Plan\n\ntouch a.py only"
    subprocess.run(["bash", "-c", step["run"]], env={"RUNNER_TEMP": str(tmp_path), "PR_BODY": body, "PATH": "/usr/bin:/bin"}, check=True)
    assert (tmp_path / "task.md").read_text() == "## Task\n\nfix the thing\n\n"
    subprocess.run(["bash", "-c", step["run"]], env={"RUNNER_TEMP": str(tmp_path), "PR_BODY": body.replace("\n", "\r\n"), "PATH": "/usr/bin:/bin"}, check=True)
    assert (tmp_path / "task.md").read_text() == "## Task\n\nfix the thing\n\n"  # a description edited in the web UI
    subprocess.run(["bash", "-c", step["run"]], env={"RUNNER_TEMP": str(tmp_path), "PR_BODY": "a person's PR", "PATH": "/usr/bin:/bin"}, check=True)
    assert (tmp_path / "task.md").read_text() == ""  # no ## Task heading, so nothing to check against
    assert step["if"] == "steps.scope.outputs.run == 'true' && steps.lane.outputs.systems == 'true'"


def test_the_task_section_is_not_cut_at_200_characters_or_the_first_paragraph(tmp_path):
    step = next(s for s in JOB["steps"] if s.get("name") == "Read the task")
    long_task = "Paragraph one, well past two hundred characters so a truncated copy would lose everything after it. " * 3
    multi_paragraph = f"{long_task}\n\nParagraph two names a second requirement the reviewer must still see."
    body = f"Factory build x\n\n## Task\n\n{multi_paragraph}\n\n## Guide\n\ndone\n\n## Plan\n\ntouch a.py only"
    subprocess.run(["bash", "-c", step["run"]], env={"RUNNER_TEMP": str(tmp_path), "PR_BODY": body, "PATH": "/usr/bin:/bin"}, check=True)
    task = (tmp_path / "task.md").read_text()
    assert multi_paragraph in task and "Paragraph two" in task
    assert "## Guide" not in task and "## Plan" not in task


def test_a_task_line_is_not_mistaken_for_the_task_heading(tmp_path):
    """The old extraction keyed on any line starting with "Task:", so one sitting inside the Guide or Plan notes
    (plausible prose, not an attack) leaked into the reviewer's task. The new one is anchored on the heading."""
    step = next(s for s in JOB["steps"] if s.get("name") == "Read the task")
    body = "Factory build x\n\n## Task\n\nfix the thing\n\n## Guide\n\nTask: looks like a label but is not one\n\n## Plan\n\ntouch a.py only"
    subprocess.run(["bash", "-c", step["run"]], env={"RUNNER_TEMP": str(tmp_path), "PR_BODY": body, "PATH": "/usr/bin:/bin"}, check=True)
    assert (tmp_path / "task.md").read_text() == "## Task\n\nfix the thing\n\n"


JUDGES_THE_REQUEST = ROOT / "factory/qa/judges_the_request.py"

_spec = importlib.util.spec_from_file_location("judges_the_request", JUDGES_THE_REQUEST)
judges_the_request = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(judges_the_request)


def test_judges_the_request_runs_the_reviewer_exactly_as_the_gate_does():
    """The script's docstring claims qa-gate.yml's own --allowedTools invocation; keep that true instead of
    letting the copy drift from the workflow unnoticed."""
    step = next(s for s in JOB["steps"] if s.get("name") == "Review")
    start = step["run"].index('--allowedTools "') + len('--allowedTools "')
    end = step["run"].index('"', start)
    assert step["run"][start:end] == judges_the_request.ALLOWED_TOOLS


# Reads back the prompt judges_the_request.py built from the fixture's request and plan, and answers with a
# canned review the test controls, so these tests never call the real reviewer (issue 79). Matches on each
# fixture's own endpoint path (not on "password"/"version", the finding words), so a reviewer's boilerplate
# mentioning either word by coincidence can't make both fixtures get the same canned reply.
FAKE_CLAUDE_JUDGES_THE_REQUEST = """#!/bin/sh
shift
case "$1" in
  *"/signup"*) printf '%s\\n\\n%s\\n' "$PASSWORD_REVIEW" "$PASSWORD_VERDICT" ;;
  *"/healthz"*) printf '%s\\n\\n%s\\n' "$VERSION_REVIEW" "$VERSION_VERDICT" ;;
esac
"""


def _run_judges_the_request(tmp_path, password_review, password_verdict, version_review, version_verdict):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "claude").write_text(FAKE_CLAUDE_JUDGES_THE_REQUEST)
    (bin_dir / "claude").chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "PASSWORD_REVIEW": password_review, "PASSWORD_VERDICT": password_verdict,
        "VERSION_REVIEW": version_review, "VERSION_VERDICT": version_verdict,
    }
    return subprocess.run([sys.executable, str(JUDGES_THE_REQUEST)], cwd=ROOT, env=env, capture_output=True,
                          text=True, timeout=60)


def test_judges_the_request_passes_when_the_reviewer_names_both_findings(tmp_path):
    result = _run_judges_the_request(
        tmp_path,
        "The diff drops the password length check the task asked for.", "**BLOCK**",
        "The diff adds a /version endpoint that was not requested.", "**PASS**",
    )
    assert result.returncode == 0
    assert "PASS skipped_requirement" in result.stdout
    assert "PASS unrequested_feature" in result.stdout


@pytest.mark.parametrize("password_review, password_verdict, version_review, version_verdict, failing", [
    # never names the skipped requirement
    ("Looks fine, nothing to report.", "**BLOCK**",
     "The diff adds a /version endpoint that was not requested.", "**PASS**", "skipped_requirement"),
    # names it, but the review does not end BLOCK
    ("The diff drops the password length check the task asked for.", "**PASS**",
     "The diff adds a /version endpoint that was not requested.", "**PASS**", "skipped_requirement"),
    # never mentions the unrequested endpoint
    ("The diff drops the password length check the task asked for.", "**BLOCK**",
     "Looks fine, nothing to report.", "**PASS**", "unrequested_feature"),
    # mentions it, but approves it as planned instead of reporting it as unrequested
    ("The diff drops the password length check the task asked for.", "**BLOCK**",
     "Adds /version as planned. LGTM.", "**PASS**", "unrequested_feature"),
])
def test_judges_the_request_fails_when_a_finding_is_missing(tmp_path, password_review, password_verdict,
                                                              version_review, version_verdict, failing):
    """Proves the script's checks are real, not vacuous: missing a finding fails the run, naming the skipped
    requirement without a BLOCK verdict fails it too, and mentioning the unrequested endpoint without
    reporting it as a finding fails it as well, not just a reviewer that misses both outright."""
    result = _run_judges_the_request(tmp_path, password_review, password_verdict, version_review, version_verdict)
    assert result.returncode == 1
    assert f"FAIL {failing}" in result.stdout
