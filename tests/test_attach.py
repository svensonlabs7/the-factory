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
ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}


def fake_gh(tmp_path, body):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "gh").write_text("#!/bin/sh\n" + body)
    (bin_dir / "gh").chmod(0o755)
    return {**ENV, "PATH": f"{bin_dir}:{ENV['PATH']}", "STATE": str(tmp_path)}


def test_protect_requires_the_statuses_the_factory_posts_for_each_lane():
    protect = (ROOT / "factory/qa/protect.sh").read_text()
    contexts = json.loads(re.search(r"<<'JSON'.*?\n(.*?)\nJSON", protect, re.S)[1])["required_status_checks"]["contexts"]
    assert contexts == [f"gate / {lane.check}" for lane in reviews.REPO_LANES]
    assert set(reviews.SKILLS) == {lane.skill.lstrip("/") for lane in reviews.LANES}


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
    assert "under vendor/" in reviews.prompt(ux, "origin/main", "", "")  # only the UX lane skips vendored code
    assert all("under vendor/" not in reviews.prompt(lane, "origin/main", "", "") for lane in (thermo, ponytail))
    assert reviews.in_scope(ux, ["src/app.tsx"]) and not reviews.in_scope(ux, ["src/app.py"]) and reviews.in_scope(thermo, [])


def test_only_the_lane_with_systems_gets_the_original_task_and_it_comes_before_the_plan():
    thermo, ponytail, _ = reviews.LANES
    text = reviews.prompt(thermo, "origin/main", "touch a.py only", "", task="add a retry to the uploader")
    assert "## Task\n\nadd a retry to the uploader" in text and text.index("## Task") < text.index("## Plan")
    assert "nothing it did not" in text
    assert "## Task" not in reviews.prompt(ponytail, "origin/main", "", "", task="add a retry to the uploader")
    assert "## Task" not in reviews.prompt(thermo, "origin/main", "", "")  # no task: nothing to check against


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


def diff(path, line):
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -0,0 +1 @@\n+{line}\n"


@pytest.mark.parametrize("text, strict", [
    (diff("site/index.html", "<h1>Hello</h1>"), False),
    (diff(".factory/preview.sh", "# needs no secrets") + diff("README.md", "log in first") + diff("package-lock.json", "session"), False),
    (diff("site/index.html", "the author of the login page"), True),
    (diff("site/about.html", "the author"), False),
    (diff("site/index.html", "<h1>Hello</h1>") + diff("app.py", "charge(payment)"), True),
    (diff("src/auth.ts", "export {}"), True),
])
def test_code_that_handles_logins_payments_or_data_keeps_the_strict_bar(text, strict):
    assert reviews.sensitive(text) is strict


def test_the_lighter_bar_replaces_the_skills_own_and_only_when_asked():
    thermo = reviews.LANES[0]
    strict, light = (reviews.prompt(thermo, "origin/main", "", "", faults_only=faults_only) for faults_only in (False, True))
    assert "the skill's own approval rules. If it has none" in strict and reviews.FAULTS not in strict
    assert reviews.FAULTS in light and "Follow the skill's own" not in light


def test_a_passed_lane_is_settled_only_when_the_fix_is_outside_its_scope():
    def rerun(fixed, **before):
        ran, earlier = [], reviews.Earlier("abc", {"tests": "pass", "thermo-nuclear": "pass", "ponytail-review": "pass", "ux-laws": "pass", **before}, {}, fixed)
        results, _, _ = reviews.gate(["ui/page.tsx"], lambda lane: ran.append(lane.check) or "**PASS**", lambda *_: None, earlier)
        assert set(results.values()) == {"pass"}
        return ran

    everything = [lane.check for lane in reviews.REPO_LANES]
    assert rerun(["app.py"]) == [check for check in everything if check != "ux-laws"]
    assert rerun(["ui/page.tsx"]) == rerun(["app.py"], **{"ux-laws": "fail"}) == everything


def test_a_rewritten_branch_or_an_unfinished_review_is_reviewed_in_full():
    reviewed = {"head": "abc", "results": {}, "texts": {"thermo-nuclear": f"{reviews.REVIEW_NOT_RUN}: crashed"}}
    assert reviews.earlier(None, "def", lambda *_: "") is None
    assert reviews.earlier(reviewed, "def", lambda *_: "older") is None
    kept = reviews.earlier(reviewed, "def", lambda *args: "abc" if args[0] == "merge-base" else "a.py\nb.py")
    assert kept.fixed == ["a.py", "b.py"] and kept.words(reviews.LANES[0]) == ""


def test_the_lane_loop_gives_every_lane_a_final_status_even_when_one_breaks_or_times_out():
    posted = []
    outcomes = {"tests": "**PASS**", "thermo-nuclear": RuntimeError("fetch failed"), "ponytail-review": None}

    def run_lane(lane):
        outcome = outcomes[lane.check]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    results, texts, not_run = reviews.gate(["app.py"], run_lane, lambda lane, state, why: posted.append((lane.check, state, why)))
    finals = {check: state for check, state, _ in posted if state != "pending"}
    assert finals == {"tests": "success", "thermo-nuclear": "error", "ponytail-review": "error", "ux-laws": "success"}  # none left pending
    assert not_run == ["thermo-nuclear", "ponytail-review"] and results["ux-laws"] == "pass"  # ux-laws: no UI file changed
    assert "could not run (RuntimeError)" in texts["thermo-nuclear"] and "passed the 15-minute limit" in texts["ponytail-review"]
    assert all(texts[check].startswith(reviews.REVIEW_NOT_RUN) for check in not_run)


@pytest.mark.parametrize("review, final, result", [("Fine.\n**PASS**", "success", "pass"), ("Two bugs.\n**BLOCK**", "failure", "fail"),
                                                   ("", "error", "fail")])
def test_a_lane_maps_its_verdict_to_its_status(review, final, result):
    posted = []
    results, _, not_run = reviews.gate(["ui/page.tsx"], lambda lane: review, lambda lane, state, why: posted.append((lane.check, state)))
    assert [state for check, state in posted if check == "ux-laws"] == ["pending", final]  # in scope: a UI file changed
    assert results["ux-laws"] == result and (not_run == list(results)) == (final == "error")
