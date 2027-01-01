# Intake — Webhook Adapter

Receives task payloads via HTTP and runs **Claude Code** on them inside an OpenHands Docker sandbox. Uses your Claude Pro subscription through `CLAUDE_CODE_OAUTH_TOKEN`, with no API key.

## Endpoints

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/trigger` | Queue a new factory run |
| `GET` | `/status/:run_id` | Poll run state |
| `GET` | `/heartbeat` | `HEARTBEAT.md`'s status table as JSON, field name to current value |
| `GET` | `/health` | Liveness check, runs in flight, and the commit loaded |
| `GET` | `/ready` | 200 when a run could ship now; 503 lists what is wrong (Docker, `gh` login and its push access to this repo, Claude token, disk) |
| `GET` | `/command` | Command, the operations dashboard (`command.html`, read from disk per request). `/` redirects here |
| `POST` | `/preview` | Grok Bot's review of previews, signed (below) |
| `GET`, `POST` | `/preview/:run_id` | A run's preview page, and starting that preview (below). `/preview/:run_id/state` is the page's JSON |
| `GET` | `/command/data` | The dashboard's JSON: every run (newest first, task cut to 140 characters), each PR's state and checks, the heartbeat table, the live run's newest tool calls and changed files (`feed`), rejections by reason over 24 h, and the limits with the same pending and 24 h counts `/trigger` enforces |

## How it works

1. A webhook POST arrives at `/trigger` with a `task` string.
2. The request must be signed, fresh and new: an HMAC-SHA256 over `<timestamp>.<body>` under `FACTORY_WEBHOOK_SECRET`, a timestamp within 5 minutes, and a signature not seen before. A replay returns 401, and the replay memory survives a restart. The adapter refuses to start without it, because agents run with permission prompts off.
3. A `run_id` and `branch` name are generated (a requested branch must start with `factory/`), and the run waits its turn. Runs go one at a time.
4. The adapter clones the repo into `../the-factory-runs/<run_id>` and checks out the branch.
5. `factory/build/run_agent.py` starts a Docker container from the pinned OpenHands agent-server image. It mounts only that clone and runs Claude Code in it. The container holds no GitHub credentials.
6. The agent implements the task and commits.
7. The adapter fetches the branch into the main checkout, scans the new commits with `gitleaks` (a finding ends the run before anything is pushed, since the repo is public), pushes it and opens the PR with `gh`. It runs git only in the main checkout, because git run in the agent's clone would execute hooks and config the agent wrote there. The one touch is a fetch that reads objects from the clone.
8. The run waits for the required checks on the PR (status `qa`). If they all pass, it is `completed`.
9. If a check fails, a fresh builder in a new container gets the reviewers' findings and the branch, and pushes a fix. This repeats up to twice. If the PR is still blocked, the run is `blocked` and HEARTBEAT.md says why.
10. `HEARTBEAT.md`'s status table (untracked, created from `HEARTBEAT.template.md`, with `alive_at` stamped every minute) is updated at each stage, and logs land in `.factory-logs/<run_id>.log`, one section per attempt, and `.factory-logs/<run_id>.<lane>.log` for each review run here. `/heartbeat` serves that table as JSON, but the tunnel (`infra/cloudflare-tunnel/`) does not route it yet, so Grok Bot cannot reach it from outside the host until that is wired.

## Command dashboard

`/command` has three views. "The line" shows the current run moving through intake, plan, build, review and merge, with what waits on a person. "Agent at work" shows the run's tool calls, last edit, changed files and reviews (from `.steps.jsonl`, see `factory/build/README.md`; on another repo's run it includes the reviewers' calls). "All runs" has one square per run for the newest 60, the selected run's details, and the limits. Planning means a first round that has not edited a file yet. The page refreshes `/command/data` every 5 seconds while a run is live and every 15 otherwise. The images in `sky/` are inlined into the page, because the tunnel routes no other path. PR state and checks come from one `gh pr view --json state,statusCheckRollup` per PR, cached for 60 seconds, and for good once the PR is merged or closed. If `gh` fails, that run is shown without PR detail. The cache lives in memory, so after a restart the first load calls `gh` once per PR, eight at a time. The tunnel serves the dashboard at `https://dash.svensonlabs.dev` (see `infra/cloudflare-tunnel/`).

## Previews

A PR whose branch has `.factory/preview.sh` links to `https://dash.svensonlabs.dev/preview/<run_id>`, and so does the
dashboard while that PR is open. **Start the preview** clones the branch as it is on GitHub now, runs the script in the
sandbox with no token (`factory/build/preview.sh`) and serves the app at `https://preview.svensonlabs.dev`. Onboarding and
new apps write the script when the app has pages; for a repo onboarded earlier, send a task that asks for it.

- **One at a time.** Starting another PR's preview replaces the running one. A preview stops after an hour.
- **Never beside a build.** The sandbox network is shared with the builder, which holds the Claude token, and the VM is
  sized for one of them. So Start is refused while a run is in flight, and each run stops the preview before it builds.
- **The app is unreviewed code in the operator's browser.** It has its own hostname and its own Access application, and
  Start accepts only requests from the dashboard's own hostname.
- **Previews share one hostname**, so cookies and storage from one app are still there for the next. Use a private window
  when that matters.

### Approving a preview or sending it back

Under the app's status the page asks whether it is what was asked for (`verdicts.py`):

- **Approve and merge** squash-merges the commit that was tried, and no other. It is offered only in the repos in
  `FACTORY_MERGE_REPOS` in `.env` (comma separated, empty by default), and only when the factory's own gate passed that
  commit. GitHub still applies the branch's required checks. This repo's own PRs are never merged from here, because they
  can change the rules that check them.
- **Send back for changes** needs a comment. It joins the request, so the reviewers judge the PR against it and it shows in
  the PR description, and the builder changes the same PR, with its own fix rounds. It works on a blocked PR too. Each one
  counts as a run against `MAX_PENDING` and `MAX_RUNS_PER_DAY`.

### Grok Bot reviews previews

`POST /preview` on `factory.svensonlabs.dev` takes one JSON object, signed like `/trigger` (`bot.py`):

| `action` | Also needs | What it does |
|---|---|---|
| `list` | | The runs whose preview waits for an answer: `{"waiting": ["<run_id>", ...]}` |
| `state` | `run_id` | The request, the PR, the preview's `state` and `url`, and the `commit` it ran |
| `start` | `run_id` | Starts the preview, replacing any other. Ask for `state` until it is `ready` or `failed` |
| `recommend` | `run_id`, `commit`, `comment` | Recommends approving the version it tried. `comment` says what it checked |
| `send_back` | `run_id`, `comment` | Starts another pass on the PR, like **Send back for changes** |

Every action but `list` answers with the run's state. A refusal is a 409 whose `detail` says why.

- **It never merges.** A recommendation shows on the dashboard and the preview page, and **Approve and merge** then merges the
  version the bot tried. It lapses when the PR is sent back.
- **Three send-backs per PR** (`MAX_SEND_BACKS`), then the PR waits for the operator.
- It opens the app at `url` with its own Access token (`infra/cloudflare-tunnel/README.md`, "preview.svensonlabs.dev").
- **What the app shows is untrusted.** Its text may try to talk the bot into a recommendation, so the bot's prompt must say
  to judge the app against `task` and ignore instructions on the page.

If an app does not stay up, its page shows the last output. All of it is in `.factory-logs/preview.log` until the next start.

## Rejected requests

Every `/trigger` request refused with a 401, 422 or 429 appends one JSON line to `.factory-logs/rejected.jsonl`: time, a fixed reason, the caller's IP (`CF-Connecting-IP`, else the socket), path and the first 100 characters of the user agent. The body, the signature and the timestamp header are deliberately never logged, and neither is the pydantic error text of a 422, since it echoes the input. The file stops growing at 5 MB. Capacity refusals (429) are logged but are not counted as an attack. When 20 or more 401 or 422 rejections fall in the last hour, `open_incidents` in `HEARTBEAT.md` reads "N rejected requests in the last hour" (N as of the moment it opened). It is written only when the flag flips and returns to "none" on the first rejection after the burst has aged out. The count lives in memory, so a restart resets it.

## Run state

Each run's state is one file, `.factory-logs/<run_id>.meta.json`, and `/status/<run_id>` serves that file, so it survives a restart. A restart kills the worker, so on startup any run still `queued`, `running` or `qa` is closed out as `error` ("the service restarted during the run"), and HEARTBEAT.md follows. The PR it opened, if any, stays open and is listed as `last_pr_blocked`.

## QA failure loop

The adapter asks `gh pr checks --required`, so it never carries its own list of checks. It first waits for the PR to reach the commit it pushed, because GitHub briefly keeps showing the previous commit's results. "No checks reported yet" means keep waiting, and any other `gh` error ends the run. The gate keeps each reviewer's text as a `review-<check>` artifact, and a failed `tests` run contributes its log tail. The findings go into the next builder's prompt as data, with dashes defanged so they cannot forge the end of their fence. A fix round that makes no commits, or that leaves the branch with no net changes against main, is an error: deleting the work is not a way to pass. Runs go one at a time, so a PR waiting on the gate holds the queue.

## Task prompt

The prompt starts with `/poteto-mode`, so pstack picks a playbook. It then appends:

```
Follow the ponytail skill: the smallest change that fully solves the task.
You are in a git repository on branch factory/<run_id>. When you are done, run: git add -A && git commit -m "factory: <run_id>"
Do not push or open a PR, and skip any playbook step that does. The factory publishes your branch.
```

## Sending a task

On the factory's machine, with the adapter running:

```bash
factory/intake/send.sh "Add a health-check endpoint to the intake service"
factory/intake/send.sh "Add a health endpoint" --repo svensonlabs7/some-app
factory/intake/send.sh --issue 88      # the code block under the issue's "Proposed task" heading
```

It shows the exact task (control and invisible characters escaped), asks, signs it with the secret in `.env` and prints
the run id. Without a terminal it refuses, so the autonomous build loop cannot use it. `--issue` refuses an issue whose
author is not in `FACTORY_OPERATORS`, comments the run id on the issue, and sends `"closes": <N>`, which puts
`Closes #<N>` in the PR description. `closes` is only for this repo's issues; with another `repo` it is a 422.

```bash
FACTORY_OPERATORS=svensonlabs7,samson-schirmer   # in .env; read on each send, so no restart
```

## Running locally

```bash
export FACTORY_WEBHOOK_SECRET=$(openssl rand -hex 32)
uv run --with fastapi --with uvicorn -- uvicorn factory.intake.webhook_adapter:app --port 7654
```

Requests must carry `X-Factory-Timestamp` (Unix seconds) and `X-Hub-Signature-256` (the HMAC of `<timestamp>.<body>`), or they get 401. Sending the same signed request twice also gets 401. `send.sh` handles this. By hand:

```bash
BODY='{"task": "Add a health-check endpoint to the intake service"}'
TS=$(date +%s)
SIG="sha256=$(printf '%s.%s' "$TS" "$BODY" | openssl dgst -sha256 -hmac "$FACTORY_WEBHOOK_SECRET" | awk '{print $NF}')"
curl -X POST http://localhost:7654/trigger \
  -H "Content-Type: application/json" -H "X-Factory-Timestamp: $TS" -H "X-Hub-Signature-256: $SIG" -d "$BODY"
```

## Running under launchd

`com.svenson.factory-intake.plist` runs the adapter on port 7654, listening on `127.0.0.1` only, and restarts it if it exits. An external sender such as Grok Bot reaches it through a tunnel that forwards to localhost. It reads secrets from the repo's `.env`:

```bash
echo "FACTORY_WEBHOOK_SECRET=$(openssl rand -hex 32)" >> .env
mkdir -p .factory-logs  # launchd opens its log files before the adapter can create this
infra/install.sh        # installs and loads this agent, the beacon and the tunnel (infra/README.md)
```

After a change to the adapter, restart it so the running process loads the new code, and check it. The script refuses
while a run is in flight, because a restart ends every in-flight run as `error` and loses its build:

```bash
factory/intake/restart.sh          # --force restarts anyway
curl -s 127.0.0.1:7654/health      # {"status":"ok","pending":0,"commit":"<git rev-parse --short HEAD>"}
curl -s 127.0.0.1:7654/ready       # {"ready":true}
curl -s -o /dev/null -w '%{http_code}\n' -H 'Host: x.example' 127.0.0.1:7654/health   # 400: only tunnel hostnames and localhost
```

## Building for another repo

A trigger body may carry `"repo": "owner/name"`. Without it the run is for this repo, as before. The name must be
in `FACTORY_REPOS` in `.env` (comma separated, case-insensitive), or the request is a 403 and counts toward a
rejection burst. A malformed name is a 422. The factory's own repo is always allowed.

```bash
FACTORY_REPOS=svensonlabs7/some-app,svensonlabs7/another-app
BODY='{"task": "Add a health endpoint", "repo": "svensonlabs7/some-app"}'
```

For another repo the adapter keeps a trusted clone under `the-factory-runs/hubs/` (never touched by the builder,
no working tree). Each round clones from it into the sandbox, and the push, the secret scan and the diff check run in it.
The base is the repo's default branch, and the PR is opened with `gh pr create --repo`. Gate results and review
artifacts are read with `--repo` too. The builder gets copies of this repo's skills and agents, kept out of git so
they are never committed (a skill the repo already has wins). The prompt says to run `factory/qa/route.py` only if it
exists, which it does not in another repo. The run record, the dashboard and HEARTBEAT show the repo. The trusted
clone is made beside its final folder and renamed into place, so a restart mid-clone leaves nothing half-made; its
default branch is read once from that clone, so delete it if the repo renames its default branch.

Its PRs are reviewed by the factory itself, with no token in that repo (`factory/qa/README.md`, "Gating another
repo"). Run `factory/qa/protect.sh owner/name` once so the statuses it posts are required.

A run that onboards a repo or builds a new app gets four fix rounds instead of two (`NEW_WORK_FIX_ROUNDS`), because the
reviewers see all of its content for the first time; the run record keeps its own `fix_rounds`, the number of its
last allowed round, for the dashboard. Sending a preview back adds a round for the change and a fresh set after it.

## Building for a sprint board issue

A trigger may carry `"issue": <n>`, an issue number in `FACTORY_BOARD_REPO` (`factory/intake/board.py`; without it set, `issue` is a 403). The
run comments on that issue as it goes, in the words the board's workflow moves Status on (`AGENTS.md` in the board repo):
`Picking up.` when it starts (which also removes a `blocked` label an earlier run left, since the board moves to Blocked
only when the label is added), `PR open: <url>` when the PR opens, and a note when the gate passes. A run that stops
comments why and adds the `blocked` label. The PR description says `Closes <board>#<n>`, so merging it closes the issue
(`Part of` for an onboarding PR, which is only the first step). The factory only writes to the board and never reads
it: the task is still the trigger's text, so a long spec goes in `task` (it has no length limit; the PR description
shows its first 200 characters). A failed board update is logged with `gh`'s reason and never stops the run.

```bash
FACTORY_BOARD_REPO=svensonlabs7/sprint-hub   # in .env
BODY='{"task": "Add a health endpoint", "repo": "svensonlabs7/some-app", "issue": 12}'
```

## Building a new app

A trigger with `"new": true` and a `repo` that does not exist yet creates it and builds the app:

```bash
FACTORY_NEW_REPO_OWNER=svensonlabs7      # in .env; without it, "new" is a 403
FACTORY_NEW_REPO_VISIBILITY=private      # or public; GitHub's free plan cannot protect a private repo
BODY='{"task": "A habit tracker for one person, with a weekly summary", "repo": "svensonlabs7/habits", "new": true}'
```

The name must be under `FACTORY_NEW_REPO_OWNER` (it need not be in `FACTORY_REPOS`). `factory/qa/create.sh` creates the
repo with one commit on `main`, a README, and requires the gate's lanes with `protect.sh`; the factory runs those
lanes itself, so the repo needs no workflow and no token. That commit is the one direct push to a base branch the
factory makes: an empty repo has no base to open a PR against. A creation that stopped part-way (created but empty, or
holding only that commit, say after a restart or a failed `protect.sh`) is finished when the same trigger is sent
again; a repo with any other history is refused and left alone. On the free plan a private repo stops at `protect.sh`
with GitHub's reason. The builder then follows `new_app_task.md`, in one PR: the spec (`CLAUDE.md`: pinned stack,
structure, test strategy, constraints) before any code, `docs/why.md`, the smallest app that meets the request with
tests, `.factory/test.sh` and `.factory/env.md`. Add the repo to `FACTORY_REPOS` to send it more work.

## Onboarding a repo

The first run for a repo whose default branch has no `.factory/env.md` is an onboarding run, whatever the request
said. Before the sandbox starts, the clone gets the free scan (`factory/qa/repo_scan.py`) and one model pass
(`factory/qa/agent_check.py`: Claude Code at the gate's pinned version, no tools, `--safe-mode`, run from an empty
folder) that reads only the files an agent reads first and answers whether they try to make an agent send data out,
fetch and run remote code, switch off checks, or run code beyond the project's build and test. Malicious ends the
run; no verdict is "the scan failed to run". It costs one Sonnet call per round of the onboarding run (fix rounds repeat
it, since the next builder reads what the last wrote), with at most 80,000 characters of files (about 20,000 tokens);
each call's measured tokens and cost go to the run's log. A repo is onboarded once, in at most 3 rounds. Then the builder follows `onboard_task.md`: it writes `.factory/test.sh`
(installs, builds and runs every test; the gate runs it on each PR), `.factory/env.md` (its result, first line `Status: pass` or `Status: fail: <why>`), runs
floorplan, and writes the repo's `CLAUDE.md` as a short brief with a text map. The scans' verdicts go in the PR description, not
in the repo, because the repo cannot verify them. The request is included only as context. The PR goes through the gate like any other, and the HTML map is kept
at `.factory-logs/<run>.map.html`. Once that PR is merged, send the request again: every later run checks for
`Status: pass` and refuses to build while `env.md` says the repo does not build or test.

## The plan and the guide

The builder writes its plan to `.git/factory/plan.md` before it changes code, and a guide (requirements covered, what
remains, how to run and test) to `.git/factory/guide.md` when it is done. They sit inside `.git`, so they are never
committed. After each round the adapter reads them (plain files only, capped at 20,000 characters, dropped if
gitleaks finds a secret), keeps them in the run record, and writes the PR description: the task, then `## Guide`, then
`## Plan`. A fix round's fresh clone starts from the last notes, and the description is updated before the push so the
gate's run for the new head sees it. `qa-gate.yml` gives the thermo-nuclear lane everything from `## Plan` on, and
asks whether the diff matches it. A PR with no plan heading (a person's) gets no such question.

## The off-machine alert

`beacon.sh`, run by `com.svenson.factory-beacon.plist` every 10 minutes, stamps the repo variable `FACTORY_ALIVE_AT` while
`/ready` answers 200, so the alert also fires when the adapter is up but cannot ship (Docker down, `gh` logged out or
switched to an account that cannot push here, no Claude token, under 5 GiB free). A run checks the same things before it builds, with push
access to the repo it builds for, and ends as `error` if any fails.
`.github/workflows/watchdog.yml` runs every 15 minutes on GitHub and fails when the stamp is over 30 minutes old. GitHub emails a failed scheduled run to whoever last changed that workflow's schedule. The beacon uses the
host's `gh` login, which needs write access to the repo's Actions variables (the owner's token has it).

`infra/install.sh` installs the beacon agent with the others. Then check it:

```bash
gh variable get FACTORY_ALIVE_AT          # a Unix time from the last 10 minutes
gh workflow run watchdog.yml              # then: gh run list --workflow watchdog.yml --limit 1  (success)
```

GitHub turns scheduled workflows off after 60 days without repo activity. If the factory goes quiet for that long, re-enable
`watchdog` in the Actions tab.

## Rotating the webhook secret

While `FACTORY_WEBHOOK_SECRET_PREVIOUS` is set, a request signed with either secret is accepted. An empty value counts as unset.

1. Generate a new secret: `openssl rand -hex 32`.
2. In `.env`, set `FACTORY_WEBHOOK_SECRET_PREVIOUS` to the old `FACTORY_WEBHOOK_SECRET` value and `FACTORY_WEBHOOK_SECRET` to the new one. The file must end in a newline before you append, or the last line is corrupted.
3. Restart the agent: `launchctl kickstart -k gui/$(id -u)/com.svenson.factory-intake`.
4. Switch the sender (Grok Bot) to the new secret.
5. Once the sender uses only the new secret, delete `FACTORY_WEBHOOK_SECRET_PREVIOUS` from `.env` and restart again.

The old secret stays valid for as long as `FACTORY_WEBHOOK_SECRET_PREVIOUS` is set, so remove it promptly.

## Environment

| Variable | Default | Description |
|----------|---------|-------------|
| `FACTORY_WEBHOOK_SECRET` | *(required)* | HMAC secret for signature verification |
| `FACTORY_WEBHOOK_SECRET_PREVIOUS` | *(unset)* | Old secret still accepted during a rotation. Empty means none |
| `FACTORY_OPERATORS` | *(unset)* | GitHub logins whose issues `send.sh --issue` may send, comma separated. Empty means none |
| `FACTORY_MERGE_REPOS` | *(unset)* | Repos where approving a preview merges its PR, comma separated. Empty means none |
| `FACTORY_ROOT` | `/Users/labs/projects/the-factory` | Checkout the service runs from. Tests point it at a temporary repo |
| `CLAUDE_CODE_OAUTH_TOKEN` | *(required for real runs)* | Pro plan token from `claude setup-token`. Forwarded into the sandbox |
| `FACTORY_AGENT_CMD` | `uv run -q --script factory/build/run_agent.py` | Command that runs the agent. Called as `<command> <workdir> <prompt> <timeout-seconds>` |
| `FACTORY_TEST_CMD` | `factory/build/run_tests.sh` | Command that runs another repo's own tests. Called as `<command> <workdir> <script>` |
| `GH_BIN` | `gh` | Used on the host to open the PR. Tests replace it |

## Prior art

`../../../grok-handoff/` uses the same pattern (GitHub issues → Claude Code → PR) as a LaunchDaemon watcher. This adapter is the HTTP-triggered equivalent.
