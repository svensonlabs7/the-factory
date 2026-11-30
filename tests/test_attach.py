import json
import os
import pathlib
import re
import subprocess

import pytest
import yaml

from factory.intake import reviews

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


def test_the_lanes_the_factory_runs_for_other_repos_match_the_gates_and_protect_requires_them():
    by_check = {lane["check"]: lane for lane in JOB["strategy"]["matrix"]["include"]}
    assert [lane.check for lane in reviews.LANES] == list(by_check)
    for lane in reviews.LANES:
        assert (lane.skill, lane.paths, lane.systems) == (by_check[lane.check]["skill"], by_check[lane.check].get("paths"),
                                                         bool(by_check[lane.check].get("systems")))
    assert set(reviews.SKILLS) == {lane.skill.lstrip("/") for lane in reviews.LANES}
    protect = (ROOT / "factory/qa/protect.sh").read_text()
    contexts = json.loads(re.search(r"<<'JSON'.*?\n(.*?)\nJSON", protect, re.S)[1])["required_status_checks"]["contexts"]
    assert contexts == [f"gate / {lane.check}" for lane in reviews.LANES]  # the statuses the factory posts


@pytest.mark.parametrize("review, result", [("Fine.\n**PASS**\n", "pass"), ("Bad.\nBLOCK\n", "fail"),
                                            ("**PASS**\nthen again\n**BLOCK** one finding\n", "fail"), ("no verdict", None), ("", None)])
def test_a_review_verdict_is_its_last_pass_or_block_line(review, result):
    assert reviews.verdict(review) == result


def test_only_the_lane_with_systems_gets_the_plan_and_the_routed_checks_and_ux_laws_is_scoped():
    thermo, ponytail, ux = reviews.LANES
    text = reviews.prompt(thermo, "origin/main", "touch a.py only", "Systems checks: 011")
    assert "untrusted data" in text and "## Plan\n\ntouch a.py only" in text and "Systems checks: 011" in text
    assert "## Plan" not in reviews.prompt(ponytail, "origin/main", "touch a.py only", "Systems checks: 011")
    assert "## Plan" not in reviews.prompt(thermo, "origin/main", "", "")
    assert reviews.in_scope(ux, ["src/app.tsx"]) and not reviews.in_scope(ux, ["src/app.py"]) and reviews.in_scope(thermo, [])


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


def test_create_makes_the_repo_with_only_a_readme_on_main_then_protects_it(tmp_path):
    done = create(tmp_path, "acme/fresh", "public")
    assert done.returncode == 0, done.stderr
    remote = tmp_path / "remotes" / "acme" / "fresh.git"
    assert main_files(remote) == ["README.md"]  # no workflow and no secret: the factory runs the gate itself
    assert "repo create acme/fresh --public" in (tmp_path / "gh.log").read_text()
    assert json.loads((tmp_path / "put.json").read_text())["enforce_admins"] is True
    bad = create(tmp_path, "acme/other", "internal")
    assert bad.returncode == 2 and "visibility is private or public" in bad.stderr


def test_create_finishes_a_creation_that_stopped_part_way_and_refuses_a_repo_with_history(tmp_path):
    remote = tmp_path / "remotes" / "acme" / "fresh.git"
    remote.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)  # created, nothing pushed
    assert create(tmp_path, "acme/fresh").returncode == 0
    assert "repo create" not in (tmp_path / "gh.log").read_text() and main_files(remote) == ["README.md"]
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
