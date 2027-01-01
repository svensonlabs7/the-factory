"""Previews: the page and Start button (factory/intake/previews.py) with a stand-in sandbox, and factory/build/preview.sh with
a stand-in docker and ssh."""
import os
import pathlib
import re
import shutil
import signal
import socket
import subprocess
import time

import pytest
import yaml

from test_adapter import adapter, foreign, foreign_app, git, push_to_foreign, trigger, wait_done  # noqa: F401

ROOT = pathlib.Path(__file__).resolve().parents[1]
ORIGIN = {"Origin": "http://localhost"}
SERVE = 'cd "$1" && exec python3 -m http.server "$3" --bind 127.0.0.1\n'


@pytest.fixture
def preview(foreign_app, adapter, tmp_path, monkeypatch):  # noqa: F811
    """A finished run on acme/app whose PR has a start script. The stand-in sandbox is fake-preview.sh."""
    module, _, client = adapter
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        monkeypatch.setattr(module.previews, "PORT", free.getsockname()[1])
    push_to_foreign(tmp_path, ".factory/preview.sh", "serve\n")
    (tmp_path / "fake-preview.sh").write_text(SERVE)
    run_id = trigger(client, repo="acme/app").json()["run_id"]
    assert wait_done(client, run_id)["status"] == "completed"
    yield module, client, run_id
    module.PREVIEWS.stop()


def until(client, run_id, *states):
    for _ in range(100):
        state = client.get(f"/preview/{run_id}/state").json()
        if state["state"] in states:
            return state
        time.sleep(0.1)
    raise AssertionError(f"still {state}")


def test_a_pr_with_a_start_script_links_to_its_preview_and_start_serves_the_branch(preview, tmp_path):
    module, client, run_id = preview
    assert f"(https://dash.svensonlabs.dev/preview/{run_id})" in (tmp_path / "gh-state/body").read_text()
    assert client.get("/command/data").json()["runs"][0]["preview"] is True
    page = client.get(f"/preview/{run_id}")
    assert page.status_code == 200 and page.headers["x-frame-options"] == "DENY"
    assert client.post(f"/preview/{run_id}", headers=ORIGIN).json()["state"] == "starting"
    state = until(client, run_id, "ready", "failed")
    head = git(tmp_path / "remotes/acme/app.git", "rev-parse", f"factory/{run_id}")
    assert state["state"] == "ready" and state["commit"] and head.startswith(state["commit"])
    module.PREVIEWS.stop()
    assert client.get(f"/preview/{run_id}/state").json()["state"] == "stopped"
    assert not list(module.RUNS_DIR.glob("*-preview"))


def test_a_pr_without_a_start_script_has_no_link(foreign_app, tmp_path):  # noqa: F811
    _, _, client = foreign_app
    wait_done(client, trigger(client, repo="acme/app").json()["run_id"])
    assert "Preview the app" not in (tmp_path / "gh-state/body").read_text()


@pytest.mark.parametrize("headers", [{}, {"Origin": "https://preview.svensonlabs.dev"}, {"Origin": "null"}])
def test_only_the_dashboards_own_page_can_start_a_preview(preview, headers):
    _, client, run_id = preview
    assert client.post(f"/preview/{run_id}", headers=headers).status_code == 403
    assert client.get(f"/preview/{run_id}/state").json()["state"] == "off"


def test_a_preview_never_runs_beside_a_build(preview, monkeypatch):
    module, client, run_id = preview
    client.post(f"/preview/{run_id}", headers=ORIGIN)
    until(client, run_id, "ready")
    monkeypatch.setenv("FAKE_SLEEP", "2")
    build = trigger(client, repo="acme/app").json()["run_id"]
    assert until(client, run_id, "stopped")["busy"]
    assert client.post(f"/preview/{run_id}", headers=ORIGIN).status_code == 409
    wait_done(client, build)


def test_a_build_does_not_start_when_the_preview_will_not_stop(preview, tmp_path):
    _, client, _ = preview
    docker = tmp_path / "fake-docker.py"
    kept = docker.read_text()
    docker.write_text(kept + 'if args[:2] == ["ps", "-aq"]:\n    print("still-here")\n')
    run = wait_done(client, trigger(client, repo="acme/app").json()["run_id"])
    docker.write_text(kept)
    assert run["status"] == "error" and run["error"] == "the running preview could not be stopped"


def test_starting_another_prs_preview_replaces_the_running_one(preview):
    _, client, first = preview
    second = trigger(client, repo="acme/app").json()["run_id"]
    wait_done(client, second)
    client.post(f"/preview/{first}", headers=ORIGIN)
    until(client, first, "ready")
    assert client.get(f"/preview/{second}/state").json()["replaces"]
    client.post(f"/preview/{second}", headers=ORIGIN)
    until(client, second, "ready")
    assert client.get(f"/preview/{first}/state").json()["state"] == "off"


@pytest.mark.parametrize("script, state, output", [("echo no such module; exit 1", "failed", "no such module"), ("exit 124", "stopped", "")])
def test_an_app_that_dies_shows_its_output_and_an_hour_is_not_a_failure(preview, tmp_path, script, state, output):
    _, client, run_id = preview
    (tmp_path / "fake-preview.sh").write_text(script)
    client.post(f"/preview/{run_id}", headers=ORIGIN)
    seen = until(client, run_id, "failed", "stopped")
    assert (seen["state"], seen["output"].strip()) == (state, output)


def test_a_preview_that_outlives_its_hour_is_ended(preview, monkeypatch):
    module, client, run_id = preview
    monkeypatch.setattr(module.previews, "MAX_AGE", 0)
    client.post(f"/preview/{run_id}", headers=ORIGIN)
    until(client, run_id, "stopped")


def test_an_unknown_run_has_no_preview(adapter):  # noqa: F811
    _, _, client = adapter
    assert client.get("/preview/00000000").status_code == client.post("/preview/00000000", headers=ORIGIN).status_code == 404


def test_the_tunnel_routes_the_preview_page_and_nothing_else_new():
    rules = yaml.safe_load((ROOT / "infra/cloudflare-tunnel/config.yml").read_text())["ingress"]
    dash = next(rule["path"] for rule in rules if rule.get("hostname") == "dash.svensonlabs.dev")
    routed = [path for path in ("/", "/command", "/command/data", "/preview/0a1b2c3d", "/preview/0a1b2c3d/state",
                                "/preview/0a1b2c3d/approve", "/preview/0a1b2c3d/reject", "/preview/0a1b2c3d/other",
                                "/preview/../trigger", "/preview/", "/trigger", "/status/0a1b2c3d") if re.search(dash, path)]
    assert routed == ["/", "/command", "/command/data", "/preview/0a1b2c3d", "/preview/0a1b2c3d/state",
                      "/preview/0a1b2c3d/approve", "/preview/0a1b2c3d/reject"]


def script(tmp_path, app, ssh="exec sleep 60", egress="exit 0"):
    """preview.sh, started with stand-ins that record how they were called. `app` is what the container does."""
    build, bin_dir = tmp_path / "build", tmp_path / "bin"
    build.mkdir(), bin_dir.mkdir()
    for name in ("preview.sh", "run_agent.py"):
        shutil.copy(ROOT / "factory/build" / name, build / name)
    docker = f'echo "$*" >> {tmp_path}/docker\ncase $1 in run) {app} ;; inspect) echo 172.30.0.9 ;; esac'
    for path, text in ((build / "egress.sh", egress), (bin_dir / "docker", docker), (bin_dir / "ssh", f'echo "$*" > {tmp_path}/ssh\n{ssh}')):
        path.write_text(f"#!/bin/bash\n{text}\n")
        path.chmod(0o755)
    return subprocess.Popen([build / "preview.sh", str(tmp_path), ".factory/preview.sh", "7700"], start_new_session=True,
                            env={"PATH": f"{bin_dir}:{os.environ['PATH']}", "HOME": str(tmp_path), "CLAUDE_CODE_OAUTH_TOKEN": "the-token"})


def test_the_script_passes_on_the_apps_exit_code_and_gives_it_no_token(tmp_path):
    assert script(tmp_path, app="sleep 1; exit 124").wait(timeout=20) == 124
    docker = (tmp_path / "docker").read_text()
    assert "--network factory-sandbox" in docker and "PORT=8080" in docker and "ghcr.io/openhands/agent-server@sha256:" in docker
    assert "CLAUDE" not in docker and "the-token" not in docker
    assert docker.splitlines()[-1] == "rm -f factory-preview"
    ssh = (tmp_path / "ssh").read_text()
    assert "-L 127.0.0.1:7700:172.30.0.9:8080" in ssh and "ControlPath=none" in ssh


def test_the_script_starts_nothing_on_an_unproven_network_and_ends_when_the_connection_closes(tmp_path):
    (tmp_path / "a").mkdir(), (tmp_path / "b").mkdir()
    assert script(tmp_path / "a", app="exit 0", egress="exit 1").wait(timeout=20) == 2
    assert "run" not in (tmp_path / "a/docker").read_text().split()
    assert script(tmp_path / "b", app="exec sleep 60", ssh="exit 255").wait(timeout=20) == 1


def test_stopping_the_script_removes_the_container(tmp_path):
    process = script(tmp_path, app="exec sleep 60")
    while not (tmp_path / "ssh").exists():
        time.sleep(0.1)
    os.killpg(process.pid, signal.SIGTERM)
    assert process.wait(timeout=20) == 143
    assert (tmp_path / "docker").read_text().splitlines()[-1] == "rm -f factory-preview"
