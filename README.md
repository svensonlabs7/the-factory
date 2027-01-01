# the-factory

An autonomous software factory. Feature requests go in; verified, quality-gated PRs come out.

Built on **OpenHands** and **Claude Code**. Engineering discipline comes from **pstack**,
diffs are kept minimal by **Ponytail**, and **Thermo-Nuclear** reviews every PR.
Standalone: it shares no code or state with `the-machine`.

## Sending work to the factory

On the factory's machine, with the adapter running, `send.sh` shows the task, asks, then signs and sends it:

```bash
factory/intake/send.sh "Add a health endpoint" --repo svensonlabs7/some-app   # no --repo: this repo
```

Other senders, and any new app, use a signed JSON POST to `/trigger` ([how to sign it](./factory/intake/README.md)).

A change to this repo (no `repo` field):

```json
{"task": "Add a health-check endpoint to the intake service"}
```

A change to another allow-listed repo (`"repo": "owner/name"`). The first request for a repo
onboards it instead of building the task; send it again once the onboarding PR merges:

```json
{"task": "Add a health endpoint", "repo": "svensonlabs7/some-app"}
```

A new app (`repo` plus `"new": true`, allowed only under `FACTORY_NEW_REPO_OWNER`):

```json
{"task": "A habit tracker for one person, with a weekly summary", "repo": "svensonlabs7/habits", "new": true}
```

## Architecture

```
 ┌──────────┐   ┌────────────────┐   ┌──────────────────────┐   ┌──────────────┐   ┌────┐   ┌────────┐
 │  Intake  │──▶│    Planning    │──▶│        Build         │──▶│      QA      │──▶│ CI │──▶│ Deploy │
 │ Grok Bot │   │  /poteto-mode  │   │ OpenHands +          │   │thermo-nuclear│   │    │   │        │
 │          │   │  orchestrate   │   │ Claude Code+Ponytail │   │   review     │   │    │   │        │
 └──────────┘   └────────────────┘   └──────────────────────┘   └──────────────┘   └────┘   └────────┘
```

| Stage | Component | Responsibility |
|---|---|---|
| Intake | Signed webhook adapter (`factory/intake/`) | Take a task over HTTP and start a run. Grok Bot, the sender, is not built yet. |
| Planning | pstack `/poteto-mode` | Every build starts under `/poteto-mode`, which picks its own playbook. The `orchestrate` playbook for multi-PR work is not wired. |
| Build | OpenHands + Claude Code + Ponytail (`factory/build/`) | Claude Code runs in an OpenHands Docker sandbox with no GitHub credentials, one run at a time. The adapter publishes the PR. Ponytail keeps each diff to the minimum needed. |
| QA | Thermo-Nuclear, Ponytail review and tests (`factory/qa/`) | Run from main's copy of the workflow, so a PR cannot edit its own gate. A blocked PR goes back to a fresh builder up to twice, then to a human. |
| CI | GitHub Actions | Tests, lint, a type check of the adapter and a secret scan on every PR. |
| Deploy | `factory/intake/restart.sh` | For the factory itself: after a person merges, one command restarts it on the new code, and refuses while a build is in progress. Apps it builds for other repos stop at the merge; deploying them is up to each repo. |

## Ground rules

- Claude Code is the only build environment. No Cursor.
- Agents open PRs. They never push to the base branch.
- A PR merges only after it passes the QA gate. A person merges it on GitHub, or by approving its preview in a repo listed in `FACTORY_MERGE_REPOS`. Branch protection requires `thermo-nuclear`, `ponytail-review`, `ux-laws`, `tests`, `lint` and `secrets`.

See [`CLAUDE.md`](./CLAUDE.md) for the rules agents follow.

## Layout

```
.github/workflows/                                   QA gate, tests, a watchdog and the static site
.claude/skills/                                      pstack, Ponytail, Floorplan and the QA review skills
.claude/agents/                                      Claude Code subagents
factory/intake/                                      Signed webhook adapter, Command dashboard, QA failure loop
factory/build/                                       OpenHands sandbox runner
factory/qa/                                          QA gate notes
tests/                                               Adapter and wiring tests
infra/cloudflare-tunnel/                             Public tunnel config (no credentials)
knowledge/systems/                                   Self-taught ledger of 111 systems topics, each proven here
vendor/                                              pstack, Ponytail and Floorplan sources
```

## Status

Intake, Build and QA run end to end on one Mac under launchd. Deploying the factory's own changes is one command, run by hand after a merge. Grok Bot, automatic deploys, deploying the apps it builds, and multi-PR planning are not built. Each `factory/*` README lists what is open.
