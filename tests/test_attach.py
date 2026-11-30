import json
import os
import pathlib
import re
import subprocess

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
GATE = yaml.safe_load((ROOT / ".github/workflows/qa-gate.yml").read_text())
JOB = GATE["jobs"]["review"]
LANES = [lane["check"] for lane in JOB["strategy"]["matrix"]["include"]]
ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}


def fake_gh(tmp_path, body):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "gh").write_text("#!/bin/sh\n" + body)
    (bin_dir / "gh").chmod(0o755)
    return {**ENV, "PATH": f"{bin_dir}:{ENV['PATH']}", "STATE": str(tmp_path)}


def test_the_gate_can_be_called_and_fetches_its_files_from_the_commit_it_runs_at():
    assert set(GATE[True]) == {"pull_request_target", "workflow_call"} and "inputs" not in GATE[True]["workflow_call"]
    fetch = next(s for s in JOB["steps"] if s.get("name") == "Fetch the gate's files")
    assert fetch["if"] == "job.workflow_repository != github.repository"  # nothing to fetch in this repo's own run
    assert fetch["with"]["repository"] == "${{ job.workflow_repository }}" and fetch["with"]["ref"] == "${{ job.workflow_sha }}"


def test_the_install_step_copies_the_gate_beside_the_base_and_never_over_it(tmp_path):
    step = next(s for s in JOB["steps"] if s.get("name") == "Install the gate's files")
    assert step["if"] == "job.workflow_repository != github.repository"
    files = {".gate/.claude/skills/x/SKILL.md": "gate", ".gate/.claude/skills/y/SKILL.md": "gate", ".gate/factory/qa/scope.sh": "gate",
             ".gate/knowledge/systems/c.md": "gate", ".claude/skills/x/SKILL.md": "the repo's own", "knowledge/own.md": "own"}
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    done = subprocess.run(["bash", "-ec", step["run"]], cwd=tmp_path, check=True, capture_output=True, text=True)
    assert "kept this repo's own .claude/skills/x/SKILL.md" in done.stdout and "skills/y" not in done.stdout  # a shadowed file is named
    read = lambda name: (tmp_path / name).read_text()
    assert read(".claude/skills/x/SKILL.md") == "the repo's own" and read(".claude/skills/y/SKILL.md") == "gate"
    assert read("factory/qa/scope.sh") == "gate" and read("knowledge/systems/c.md") == "gate" and read("knowledge/own.md") == "own"


def test_a_missing_token_fails_every_lane_with_the_reason(tmp_path):
    step = next(s for s in JOB["steps"] if s.get("name") == "Check the token")
    run = lambda token: subprocess.run(["bash", "-c", step["run"].replace("${{ github.repository }}", "acme/app")], env={"TOKEN": token, "PATH": "/usr/bin:/bin"}, capture_output=True, text=True)
    assert run("sk").returncode == 0
    failed = run("")
    assert failed.returncode == 1 and "gh secret set CLAUDE_CODE_OAUTH_TOKEN --repo acme/app" in failed.stdout


def test_the_caller_pins_one_commit_and_passes_only_the_token_and_protect_requires_the_checks_it_produces():
    caller = yaml.safe_load((ROOT / "factory/qa/caller.yml").read_text().replace("__SHA__", "abc123").replace("__BRANCH__", "trunk"))
    job = caller["jobs"]["gate"]
    assert job["uses"] == "svensonlabs7/the-factory/.github/workflows/qa-gate.yml@abc123" and "with" not in job
    assert job["secrets"] == {"CLAUDE_CODE_OAUTH_TOKEN": "${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}"}  # not `inherit`: every secret
    assert caller[True]["pull_request_target"]["branches"] == ["trunk"]
    protect = (ROOT / "factory/qa/protect.sh").read_text()
    contexts = json.loads(re.search(r"<<'JSON'.*?\n(.*?)\nJSON", protect, re.S)[1])["required_status_checks"]["contexts"]
    assert contexts == [f"gate / {lane}" for lane in LANES]  # the caller's job is named gate, and each lane's job its check


def test_attach_opens_a_pr_with_the_caller_pinned_to_the_factorys_main(tmp_path):
    remote = tmp_path / "acme.git"
    seed = tmp_path / "seed"
    for args in (["init", "-q", "--bare", "-b", "trunk", str(remote)], ["clone", "-q", str(remote), str(seed)]):
        subprocess.run(["git", *args], check=True, env=ENV, capture_output=True)
    (seed / "README.md").write_text("app")
    for args in (["add", "-A"], ["commit", "-q", "-m", "seed"], ["push", "-q", "origin", "HEAD:trunk"]):
        subprocess.run(["git", *args], cwd=seed, check=True, env=ENV, capture_output=True)
    env = fake_gh(tmp_path, '''echo "$*" >> "$STATE/gh.log"
case "$1 $2" in
  "api repos/svensonlabs7/the-factory/commits/main") echo abc123def ;;
  "repo view") echo trunk ;;
  "repo clone") git clone -q "$REMOTE" "$4" ;;
  "pr create") echo https://example.invalid/pull/9 ;;
esac''')
    env["REMOTE"] = str(remote)
    done = subprocess.run([ROOT / "factory/qa/attach.sh", "acme/app"], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    workflow = subprocess.run(["git", "show", "factory/attach-gate:.github/workflows/qa-gate.yml"], cwd=remote, capture_output=True, text=True, check=True).stdout
    assert workflow.count("abc123def") == 1 and "branches: [trunk]" in workflow and "__" not in workflow.replace("__BRANCH__", "")
    log = (tmp_path / "gh.log").read_text()
    assert "pr create --repo acme/app --base trunk --head factory/attach-gate" in log
    assert subprocess.run([ROOT / "factory/qa/attach.sh", "not a repo"], env=env, capture_output=True).returncode == 2


def test_protect_requires_the_lanes_on_the_default_branch_for_admins_too(tmp_path):
    env = fake_gh(tmp_path, '''case "$1" in
  repo) echo trunk ;;
  api) echo "$*" > "$STATE/put.args"; cat > "$STATE/put.json" ;;
esac''')
    done = subprocess.run([ROOT / "factory/qa/protect.sh", "acme/app"], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert "repos/acme/app/branches/trunk/protection" in (tmp_path / "put.args").read_text()
    body = json.loads((tmp_path / "put.json").read_text())
    assert body["enforce_admins"] is True and body["required_status_checks"]["strict"] is True
    assert subprocess.run([ROOT / "factory/qa/protect.sh", "../x"], env=env, capture_output=True).returncode == 2


FAKE_GH_CREATE = '''echo "$*" >> "$STATE/gh.log"
remote="$STATE/remotes/$3.git"
case "$1 $2 $4" in
  "repo create "*) git init -q --bare -b main "$STATE/remotes/$3.git" ;;
  "repo view --json")
    [ -d "$STATE/remotes/$3.git" ] || exit 1
    case "$5" in isEmpty) git -C "$STATE/remotes/$3.git" rev-parse -q --verify main >/dev/null && echo false || echo true ;; *) echo main ;; esac ;;
  "api repos/svensonlabs7/the-factory/commits/main "*) echo abc123def ;;
  "api -X "*) cat > "$STATE/put.json" ;;
esac'''


def create(tmp_path, *args):
    env = fake_gh(tmp_path, FAKE_GH_CREATE)
    (tmp_path / "remotes" / "acme").mkdir(parents=True, exist_ok=True)
    env["FACTORY_REPO_URL"] = f"{tmp_path}/remotes/{{repo}}.git"
    return subprocess.run([ROOT / "factory/qa/create.sh", *args], env=env, capture_output=True, text=True)


def main_files(remote):
    return subprocess.run(["git", "ls-tree", "-r", "--name-only", "main"], cwd=remote, capture_output=True, text=True, check=True).stdout.split()


def test_create_makes_the_repo_with_only_the_pinned_caller_on_main_then_protects_it(tmp_path):
    done = create(tmp_path, "acme/fresh", "public")
    assert done.returncode == 0, done.stderr
    remote = tmp_path / "remotes" / "acme" / "fresh.git"
    assert main_files(remote) == [".github/workflows/qa-gate.yml"]
    workflow = subprocess.run(["git", "show", "main:.github/workflows/qa-gate.yml"], cwd=remote, capture_output=True, text=True).stdout
    assert "qa-gate.yml@abc123def" in workflow and "branches: [main]" in workflow
    assert "repo create acme/fresh --public" in (tmp_path / "gh.log").read_text()
    assert json.loads((tmp_path / "put.json").read_text())["enforce_admins"] is True
    bad = create(tmp_path, "acme/other", "internal")
    assert bad.returncode == 2 and "visibility is private or public" in bad.stderr


def test_create_finishes_a_creation_that_stopped_part_way_and_refuses_a_repo_with_history(tmp_path):
    remote = tmp_path / "remotes" / "acme" / "fresh.git"
    remote.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)  # created, nothing pushed
    assert create(tmp_path, "acme/fresh").returncode == 0
    assert "repo create" not in (tmp_path / "gh.log").read_text() and main_files(remote) == [".github/workflows/qa-gate.yml"]
    (tmp_path / "put.json").unlink()
    assert create(tmp_path, "acme/fresh").returncode == 0  # pushed but not protected: only protect runs again
    assert subprocess.run(["git", "rev-list", "--count", "main"], cwd=remote, capture_output=True, text=True).stdout.strip() == "1"
    assert (tmp_path / "put.json").exists()
    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", "-q", str(remote), str(seed)], check=True, env=ENV)
    (seed / "app.py").write_text("x = 1\n")
    for args in (["add", "-A"], ["commit", "-q", "-m", "app"], ["push", "-q", "origin", "main"]):
        subprocess.run(["git", *args], cwd=seed, check=True, env=ENV, capture_output=True)
    refused = create(tmp_path, "acme/fresh")
    assert refused.returncode == 1 and "already exists with its own history" in refused.stderr
