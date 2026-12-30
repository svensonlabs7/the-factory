"""factory/build/run_tests.sh with a stand-in docker and egress.sh: what it asks Docker for, and what its exit code means."""
import os
import pathlib
import shutil
import subprocess

import pytest

BUILD = pathlib.Path(__file__).resolve().parents[1] / "factory/build"


def run(tmp_path, egress="exit 0", docker_exit=None, script="exit 0"):
    """The stand-in docker records its arguments, then exits `docker_exit`, or runs the container's command in the workdir."""
    build, bin_dir, work = tmp_path / "build", tmp_path / "bin", tmp_path / "work"
    for folder in (build, bin_dir, work):
        folder.mkdir()
    for name in ("run_tests.sh", "run_agent.py"):
        shutil.copy(BUILD / name, build / name)
    (work / "test.sh").write_text(script)
    body = f"exit {docker_exit}" if docker_exit else f'cd {work}; while [ "$1" != -c ]; do shift; done; exec bash "$@"'
    for path, text in ((build / "egress.sh", egress), (bin_dir / "docker", f'printf "%s\\n" "$@" > {tmp_path}/args\n{body}')):
        path.write_text(f"#!/bin/bash\n{text}\n")
        path.chmod(0o755)
    env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "CLAUDE_CODE_OAUTH_TOKEN": "the-token"}
    return subprocess.run([build / "run_tests.sh", str(work), "test.sh"], env=env, capture_output=True, text=True, timeout=30).returncode


@pytest.mark.parametrize("script, code", [("exit 0", 0), ("exit 7", 1), ("exit 125", 1)])
def test_the_scripts_own_failure_is_always_1(tmp_path, script, code):
    assert run(tmp_path, script=script) == code


def test_docker_or_the_network_lock_failing_is_never_a_test_failure(tmp_path):
    assert run(tmp_path, docker_exit=125) == 125
    shutil.rmtree(tmp_path / "build"), shutil.rmtree(tmp_path / "bin"), shutil.rmtree(tmp_path / "work"), (tmp_path / "args").unlink()
    assert run(tmp_path, egress="exit 1") == 2
    assert not (tmp_path / "args").exists()  # no container starts on a network that was not proven locked


def test_the_container_gets_the_builders_image_and_network_and_no_token(tmp_path):
    assert run(tmp_path) == 0
    args = (tmp_path / "args").read_text()
    assert "--network\nfactory-sandbox\n" in args and "HTTPS_PROXY=http://172.30.0.2:8888\n" in args
    assert "ghcr.io/openhands/agent-server@sha256:" in args and "CLAUDE" not in args and "the-token" not in args
