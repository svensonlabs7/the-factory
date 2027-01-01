# /// script
# requires-python = "==3.12.*"
# dependencies = ["openhands-sdk==1.73.1", "openhands-workspace==1.73.1"]
# ///
"""Run one factory task with Claude Code inside an OpenHands Docker sandbox.

Usage: run_agent.py <workdir> <prompt> <timeout-seconds> [model]

The sandbox sees only <workdir> and holds no GitHub credentials, so the caller
publishes the branch. The only secret it receives is CLAUDE_CODE_OAUTH_TOKEN,
which bills to the Claude plan. Its network reaches only the hosts in egress/allow,
through a proxy, so that token cannot be sent anywhere else (egress.sh).
"""
import atexit
import os
import subprocess
import sys
from pathlib import Path

from openhands.sdk import Conversation
from openhands.sdk.agent import ACPAgent
from openhands.workspace import DockerWorkspace

from steps import recorder

# Pinned by digest. The tag is 1.73.1-python, which must match the SDK versions above.
SERVER_IMAGE = "ghcr.io/openhands/agent-server@sha256:b3cd97e8080844fa57492c3e4d4c6468514a5aabaa02d92cba5cb3fa661f6667"
SANDBOX_DIR = "/workspace/project"
PROXY = "http://172.30.0.2:8888"  # factory-egress, set up by egress.sh
COLIMA_SSH = Path.home() / ".colima/_lima/colima/ssh.config"


class SandboxWorkspace(DockerWorkspace):
    """The sandbox network is --internal (egress.sh), and Docker publishes no port on an internal network, so the SDK's
    health check and API calls, which go to 127.0.0.1:host_port on this Mac, would never connect. Before the first
    health check, tunnel that port through the Colima VM, which can reach the container's address on the sandbox
    network. The tunnel only carries connections in: the container gains no way out. It relies on _wait_for_health and
    _container_id in the pinned SDK (1.73.1), so check them, with a real run, when that version changes."""

    def _wait_for_health(self, *, timeout: float) -> None:
        ip = subprocess.run(["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", self._container_id],
                            capture_output=True, text=True, check=True, timeout=60).stdout.strip()
        tunnel = subprocess.Popen(["ssh", "-F", str(COLIMA_SSH), "-N", "-o", "ExitOnForwardFailure=yes",
                                   "-L", f"127.0.0.1:{self.host_port}:{ip}:8000", "lima-colima"])
        atexit.register(tunnel.terminate)  # a killed run takes it down with its process group
        super()._wait_for_health(timeout=timeout)


# The Docker VM mounts only the home directory, so <workdir> must live under it.
workdir, prompt, timeout, *model = sys.argv[1:]  # a review lane names its model; a build uses the default
# Fail closed: no run starts unless egress.sh has locked the sandbox network down and proven it.
subprocess.run([str(Path(__file__).with_name("egress.sh"))], check=True, timeout=600)
# Set here, not by the caller, so only the container uses the proxy (forward_env copies these names in).
os.environ.update(HTTPS_PROXY=PROXY, HTTP_PROXY=PROXY, NO_PROXY="localhost,127.0.0.1", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
if model:
    os.environ["ANTHROPIC_MODEL"] = model[0]
# acp_prompt_timeout is an idle limit that every progress event resets, so it ends a silent agent, not a long one.
# The adapter's AGENT_TIMEOUT is the only deadline on a round.
agent = ACPAgent(acp_command=["claude-agent-acp"], acp_prompt_timeout=float(timeout))
with SandboxWorkspace(
    server_image=SERVER_IMAGE,
    platform="linux/arm64",
    working_dir=SANDBOX_DIR,
    volumes=[f"{workdir}:{SANDBOX_DIR}"],
    network="factory-sandbox",
    forward_env=["CLAUDE_CODE_OAUTH_TOKEN", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "ANTHROPIC_MODEL"],
) as workspace:
    # The callback runs here, on the host, as each tool call reaches us; the sandbox cannot see or write the feed file.
    feed = os.environ.get("FACTORY_STEPS")
    conversation = Conversation(agent=agent, workspace=workspace, callbacks=[recorder(Path(feed), SANDBOX_DIR)] if feed else [])
    conversation.send_message(prompt)
    conversation.run()
