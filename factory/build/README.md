# Build — OpenHands + Claude Code + Ponytail

**Status: sandbox wired** (`run_agent.py`)

Takes planned work units and produces PRs. OpenHands provides sandboxed, automated
agent runs, Claude Code does the engineering under `/poteto-mode`, and Ponytail keeps
each generated diff to the minimum needed.

`run_agent.py` starts the OpenHands agent-server image (pinned by digest, arm64) in Docker and runs
Claude Code in it through the SDK's `ACPAgent`. The sandbox mounts one clone and holds no GitHub
credentials. `CLAUDE_CODE_OAUTH_TOKEN` reaches it as a container environment variable, because the
SDK masks `acp_env` when it sends it to the server. The Docker VM mounts only the home directory,
so run directories live under it. SDK and image versions must match: 1.73.1, set at the top of `run_agent.py`.

`run_tests.sh` runs another repo's own tests in the same image and network, with no agent and no token (`../qa/README.md`,
"Gating another repo"). `preview.sh` serves a PR's app the same way, for the operator to open (`../intake/README.md`, "Previews").

## Live steps

`steps.py` turns each tool call the agent makes into one line of `.factory-logs/<run_id>.steps.jsonl` (`FACTORY_STEPS`, set
by the adapter): the time, the kind of call, its title and, for an edit, the file, the lines added and removed and up to
eight changed lines. The SDK streams the calls to a callback in `run_agent.py`, on the host, so the sandbox never sees
the file. The dashboard's "Agent at work" view reads it. A failure to record is printed to the run's log and never stops
the build.

## Network lock-down

The sandbox holds the Claude token, so it must not reach arbitrary hosts. Before every run, `egress.sh`:

1. Creates the `factory-sandbox` Docker network (172.30.0.0/24) as an internal network, replacing an older non-internal one.
   Internal means no route out, and Docker's resolver answers only container names, so DNS cannot carry data out.
2. Runs `factory-egress`, a tinyproxy container at 172.30.0.2, that tunnels only to the hosts in `egress/allow`
   (Claude's API and the npm and PyPI registries). It also joins the default bridge, its only way out. It is
   recreated only when its config changes.
3. Adds a `FACTORY-EGRESS` chain to the Colima VM's `DOCKER-USER` chain (nothing from the subnet may leave it) and a
   `FACTORY-INPUT` chain to its `INPUT` chain (no new connection from the subnet to the VM itself, whose sshd reaches
   the Mac's home folder). Re-applied every run, because Colima loses them on restart.
4. Proves it: from the sandbox network a direct connection, an outside DNS lookup and a connection to the VM's sshd
   must all fail, and the proxy must pass `api.anthropic.com`. If any check fails, the script exits non-zero and the
   run does not start.

`run_agent.py` then starts the container on that network with `HTTPS_PROXY` set inside it.

Known limit: an allowed registry
accepts uploads as well as downloads, so a determined agent with its own registry account could publish data there.
Remove the registries from `egress/allow` if a project needs no dependencies.

## To decide

- [x] OpenHands deployment: local Docker on this host
- [x] How OpenHands drives Claude Code: `ACPAgent` with `claude-agent-acp`, tokens from the Claude plan
- [ ] Ponytail integration point: prompt, hook, or post-generation check
- [ ] Sandbox and permission scope per task (allowed tools, budget cap, retries). Network: locked down (see above).
- [ ] Branch/PR conventions: one PR per work unit, stacked where needed
- [ ] Hand-off to QA (`../qa/`)
