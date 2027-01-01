"""Approving a preview or sending it back (factory/intake/verdicts.py), through the adapter's own routes."""
import json
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from test_adapter import adapter, foreign, foreign_app, git, trigger, wait_done  # noqa: F401
from test_previews import ORIGIN, preview, until  # noqa: F401


@pytest.fixture
def merging(monkeypatch):
    """acme/app opted in. Request it before `preview`, because the adapter reads the env on import."""
    monkeypatch.setenv("FACTORY_MERGE_REPOS", "Acme/App")


def tried(client, run_id):
    client.post(f"/preview/{run_id}", headers=ORIGIN)
    return until(client, run_id, "ready")["tried"]


def calls(tmp_path, verb):
    return [line for line in (tmp_path / "gh-state/calls.log").read_text().splitlines() if line.startswith(f"pr {verb}")]


def approve(client, run_id, commit, headers=ORIGIN):
    return client.post(f"/preview/{run_id}/approve", json={"commit": commit}, headers=headers)


def reject(client, run_id, comment="make the title blue", headers=ORIGIN):
    return client.post(f"/preview/{run_id}/reject", json={"comment": comment}, headers=headers)


def test_approving_merges_exactly_the_commit_that_was_tried_and_only_once(merging, preview, tmp_path):  # noqa: F811
    _, client, run_id = preview
    commit = tried(client, run_id)
    assert commit == git(tmp_path / "remotes/acme/app.git", "rev-parse", f"factory/{run_id}")
    assert client.get(f"/preview/{run_id}/state").json()["no_merge"] == ""
    assert approve(client, run_id, commit).status_code == 204
    assert calls(tmp_path, "merge") == [f"pr merge https://example.invalid/pull/1 --squash --match-head-commit {commit}"]
    assert client.get(f"/preview/{run_id}/state").json()["stage"] == "merged"
    assert approve(client, run_id, commit).status_code == reject(client, run_id).status_code == 409
    assert len(calls(tmp_path, "merge")) == 1


def test_nothing_merges_before_the_app_was_tried_or_for_another_commit(merging, preview, tmp_path):  # noqa: F811
    _, client, run_id = preview
    head = git(tmp_path / "remotes/acme/app.git", "rev-parse", f"factory/{run_id}")
    assert approve(client, run_id, head).status_code == 409
    tried(client, run_id)
    assert approve(client, run_id, "0" * 40).status_code == 409
    assert not calls(tmp_path, "merge")


def test_a_commit_the_gate_did_not_pass_cannot_be_approved(merging, preview, tmp_path):  # noqa: F811
    _, client, run_id = preview
    clone = tmp_path / "pushed-by-hand"
    git(tmp_path, "clone", "-q", "-b", f"factory/{run_id}", str(tmp_path / "remotes/acme/app.git"), str(clone))
    git(clone, "commit", "-q", "--allow-empty", "-m", "unreviewed")
    git(clone, "push", "-q", "origin", "HEAD")
    assert approve(client, run_id, tried(client, run_id)).status_code == 409
    assert not calls(tmp_path, "merge")


def test_a_run_the_gate_blocked_can_be_sent_back_but_not_merged(merging, preview, monkeypatch, tmp_path):  # noqa: F811
    _, client, _ = preview
    monkeypatch.setenv("FAKE_REVIEWS", "thermo-nuclear")
    run_id = trigger(client, repo="acme/app").json()["run_id"]
    assert wait_done(client, run_id)["status"] == "blocked"
    response = approve(client, run_id, tried(client, run_id))
    assert response.status_code == 409 and "thermo-nuclear" in response.json()["detail"]
    monkeypatch.setenv("FAKE_REVIEWS", "pass")
    assert reject(client, run_id).status_code == 204
    done = wait_done(client, run_id)
    assert done["status"] == "completed" and not done["blocking_reason"]
    assert not calls(tmp_path, "merge")


def test_a_repo_that_is_not_opted_in_merges_on_github(preview, tmp_path):  # noqa: F811
    _, client, run_id = preview
    assert "off for this repo" in approve(client, run_id, tried(client, run_id)).json()["detail"]
    assert not calls(tmp_path, "merge")


def test_a_merge_github_refuses_is_reported_and_can_be_tried_again(merging, preview, monkeypatch):  # noqa: F811
    _, client, run_id = preview
    commit = tried(client, run_id)
    monkeypatch.setenv("FAKE_MERGE_REFUSED", "1")
    refused = approve(client, run_id, commit)
    assert refused.status_code == 502 and "policy prohibits" in refused.json()["detail"]
    monkeypatch.delenv("FAKE_MERGE_REFUSED")
    assert approve(client, run_id, commit).status_code == 204


def test_sending_back_changes_the_same_pr_and_the_reviewers_see_the_comment(preview, monkeypatch, tmp_path):  # noqa: F811
    _, client, run_id = preview
    first = tried(client, run_id)
    # The branch then has 2 commits: the reviewers block that one, so the pass also uses a fix round of its own.
    monkeypatch.setenv("FAKE_REVIEWS", "pass,thermo-nuclear,pass")
    assert reject(client, run_id).status_code == 204
    assert reject(client, run_id).status_code == 409  # already being changed
    run = wait_done(client, run_id)
    assert (run["status"], run["attempt"], run["fix_rounds"]) == ("completed", 2, 3)
    assert len(calls(tmp_path, "create")) == 1
    assert run["head"] != first and run["head"] == git(tmp_path / "remotes/acme/app.git", "rev-parse", f"factory/{run_id}")
    prompt, body = (tmp_path / "agent-state/last-prompt").read_text(), (tmp_path / "gh-state/body").read_text()
    assert "#### requester\nmake the title blue" in prompt
    assert body.index("## Task") < body.index("the requester asked for this change:\nmake the title blue")
    assert client.get(f"/preview/{run_id}/state").json()["stage"] == "open"


@pytest.mark.parametrize("comment", ["", "  \n", "x" * 4001, "use ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"])
def test_an_empty_long_or_secret_comment_is_refused(preview, comment):  # noqa: F811
    _, client, run_id = preview
    assert reject(client, run_id, comment).status_code == 422
    assert client.get(f"/status/{run_id}").json()["status"] == "completed"


@pytest.mark.parametrize("headers", [{}, {"Origin": "https://preview.svensonlabs.dev"}])
def test_only_the_dashboards_own_page_can_answer(merging, preview, tmp_path, headers):  # noqa: F811
    _, client, run_id = preview
    commit = tried(client, run_id)
    assert approve(client, run_id, commit, headers).status_code == reject(client, run_id, headers=headers).status_code == 403
    assert not calls(tmp_path, "merge") and client.get(f"/status/{run_id}").json()["status"] == "completed"


def test_a_pr_closed_on_github_takes_no_answer(merging, preview, monkeypatch):  # noqa: F811
    module, client, run_id = preview
    monkeypatch.setattr(module.VERDICTS, "_gh", lambda *args: json.dumps({"state": "CLOSED", "statusCheckRollup": []}))
    module.dashboard._pr_cache.clear()
    assert client.get(f"/preview/{run_id}/state").json()["stage"] == "closed"
    assert reject(client, run_id).status_code == 409


def test_every_send_back_counts_against_the_daily_limit(preview, monkeypatch):  # noqa: F811
    module, client, run_id = preview
    assert reject(client, run_id).status_code == 204
    wait_done(client, run_id)
    assert client.get("/command/data").json()["limits"]["runs_24h"] == 2
    monkeypatch.setattr(module, "MAX_RUNS_PER_DAY", 2)
    assert reject(client, run_id).status_code == 429
    assert client.get(f"/status/{run_id}").json()["status"] == "completed"


def test_a_send_back_and_a_trigger_cannot_both_take_the_last_place(preview, monkeypatch):  # noqa: F811
    module, client, run_id = preview
    monkeypatch.setattr(module, "MAX_RUNS_PER_DAY", 2)
    counted = module._runs
    monkeypatch.setattr(module, "_runs", lambda: (counted(), time.sleep(0.3))[0])  # both would have counted before either wrote
    with ThreadPoolExecutor(2) as pool:
        codes = [job.result().status_code for job in (pool.submit(reject, client, run_id), pool.submit(trigger, client, repo="acme/app"))]
    assert codes in ([204, 429], [429, 202])
