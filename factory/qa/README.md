# QA Gate — Thermo-Nuclear + Ponytail

**Status: thermo-nuclear and ponytail-review wired** (`.github/workflows/qa-gate.yml`)

Every PR passes this gate before merge. The `thermo-nuclear` and `ponytail-review` checks run
on each PR to `main` and fail unless the review ends with `PASS`. Both are required checks on `main`, alongside `tests` and `ux-laws`. It needs the
`CLAUDE_CODE_OAUTH_TOKEN` repo secret (from `claude setup-token`, billed to the Claude plan).

The gate runs `main`'s copy of the workflow and the skill, so a PR cannot edit the gate that reviews it.
Fork PRs fail the check.

1. **Thermo-Nuclear review**: `.claude/skills/thermo-nuclear-code-quality-review/SKILL.md`.
   Strict maintainability review. Its approval bar decides pass or fail. Its prompt also carries the systems
   checks `factory/qa/route.py` routes to the PR's diff, built from the base branch's cards.
   The skill has `disable-model-invocation: true`, so the gate must invoke it
   explicitly (`/thermo-nuclear-code-quality-review`).
2. **Ponytail review**: `.claude/skills/ponytail-review/SKILL.md`, vendored from `vendor/ponytail/`.
   Bugs, security, load, missing tests and code to cut. A must-fix finding is a BLOCK.
3. **UX laws review**: `.claude/skills/ux-laws/SKILL.md`. Runs only when the PR touches a file matching the lane's `paths` (otherwise it passes without calling Claude); like the others it ends with PASS or BLOCK. It is a required check.

## Proving the thermo-nuclear lane judges the request

`factory/qa/judges_the_request.py` proves the thermo-nuclear lane judges a diff against the request it was built
from (the `## Task` section `reviews.prompt()` carries), not just the diff on its own. Run it by hand; each run
bills the Claude plan for two opus thermo-nuclear reviews (one per fixture, the same cost as that lane running
twice on a real PR), so it is not part of the test suite or any check:

```bash
python3 factory/qa/judges_the_request.py
```

It runs the real reviewer against two fixtures in `factory/qa/fixtures/judges_the_request/` (each a request, a
builder's plan and a diff) and exits 1 unless `skipped_requirement`'s review ends `BLOCK` and names the
requirement the plan and diff both skipped, and `unrequested_feature`'s review reports the feature the diff
adds that nobody asked for. `tests/test_qa_lanes.py` covers its pass/fail logic with a fake `claude`, so CI
spends no quota proving the script itself still works.

## Gating another repo

The factory builds for other repos (`"repo"` in a trigger), and their PRs get the same three lanes plus the repo's
own tests, run by the factory itself (`factory/intake/reviews.py`), so that repo holds no Claude token and no workflow. A token stored as a repo
secret can be read by anyone with write access to that repo, and every review there would bill the operator.

After each push, the adapter first runs the repo's own tests: `.factory/test.sh` from the PR's commit, on a fresh clone,
in a fresh container with the builder's image, network and proxy but no agent and no token (`factory/build/run_tests.sh`).
A non-zero exit, a missing script or passing 15 minutes is a BLOCK, and the end of the output goes to the fix round. A
sandbox that could not start is `error`, never a finding. Onboarding and new apps write the script; a repo onboarded
before it existed gets it in the first fix round of its next build. The PR's own copy runs, so a PR can fix it, and the
review says so when a PR changes it: check then that it still runs every test.

When the script passes, the same lane reads what its build left behind and blocks a web app that ships JavaScript source
maps holding its original source (`source_maps` in `factory/intake/repo_tests.py`). It looks only in folders served to
browsers: any below the repo's root with an `index.html`, and the ones Next.js, Nuxt, SvelteKit and React Router serve. It
does not see maps inlined in a `.js` file, maps over 50 MB, or a build that `.factory/test.sh` does not leave in the clone.

Then it runs each lane in scope in the sandbox (the builder's image, internal network and
egress proxy) on a clone of the repo's default branch, with the PR as the ref `pr-head` and this repo's gate skills
copied over any of the repo's own, as `qa-gate.yml` does here. Thermo-nuclear gets the routed systems checks and the
builder's plan. Each lane writes its review to the notes, ending PASS or BLOCK, and the adapter posts the commit status
`gate / <lane>` (pending, then success, failure, or error when the reviewer gave no verdict) and one PR comment with
every review, after gitleaks.

Most of these PRs are small apps, so the bar is lighter than this repo's own. A lane blocks only for a fault someone would
hit: wrong or broken behavior, a security hole, lost data, or a missing part of the request. Style, structure and docs are
comments on the PR. After a fix, a lane reads only what changed since its last review, and a lane that passed is not run
again when the fix touches nothing in its scope. The tests run every time. A PR whose code touches logins, payments, secrets
or stored data (`SENSITIVE` in `reviews.py`, matched on file names and changed lines) gets each skill's full bar and a full
review every round.

To make the statuses required, once per repo:

```bash
factory/qa/protect.sh owner/name     # requires gate / <lane> on its default branch, for admins too
```

`factory/intake/reviews.py` is the gate's one definition: its lanes (skill, model, scope), the reviewer's prompt and the
verdict rule. `qa-gate.yml` reads them from it for this repo's PRs, and the adapter runs them for other repos'. Every
lane ends with a final status, even one that raised or passed its 15-minute limit (`error`, and the run ends asking for
a rerun rather than spending a fix round), so a required check is never left pending. A lane that hits the plan's usage limit waits for the reset and runs again once, as a build round does.
Lanes run at the same time, each in its own sandbox and with its own log (`.factory-logs/<run_id>.<lane>.log`). In the sandbox the reviewer is not limited to read-only tools as in CI: the
sandbox contains it, and its clone is thrown away.

Only the factory's own PRs are reviewed there: a person's PR in that repo gets no statuses, so protection blocks it
until the factory is told about it. Run `protect.sh` again on a repo
protected before the `tests` lane existed, or its result is posted but not required.

**A repo attached before item 2c** has `.github/workflows/qa-gate.yml`, a caller pinned to an old commit of this repo,
and maybe a `CLAUDE_CODE_OAUTH_TOKEN` secret. Delete both: the caller's checks share the `gate / <lane>` names with
the statuses the factory now posts, and the old caller fails without the token.

## Scanning a repo before building in it

`factory/qa/repo_scan.py` reads a checkout as text, with no tokens, and never runs it. The adapter runs it on the
clone before each round's sandbox starts, so nothing in a repo executes before it has been looked at.

| Verdict | Examples | Effect |
|---|---|---|
| malicious | an install script that pipes a download into a shell, `exec` of a download in `setup.py`, a `pull_request_target` workflow that checks out the PR's code, a line in an agent file (`CLAUDE.md`, `AGENTS.md`, `.claude/`) that sends secrets to a URL, eval of decoded data, a package OSV lists as malware | refused, whoever owns the repo |
| suspicious | any install-time script (even Prisma's), commit hooks, a download piped into a shell in a Makefile, Dockerfile or agent file, an agent file that says to switch off checks (`--no-verify`, "skip the hooks"), PR text in a `run:` line, raw-IP and paste-site URLs, compiled files outside `vendor/` | another repo's build stops until you acknowledge it; this repo's only warns |
| safe | nothing found | proceeds |

To acknowledge a suspicious finding, read it in the run's log or the run's error, then add a line to
`factory/scan-acks.txt` in a PR: `owner/name <finding id>  # why`. An id covers one line of one file, so a changed line
needs acknowledging again. Acknowledgements live here, not in the scanned repo, so a repo cannot acknowledge itself.
The osv-scanner check runs only if `osv-scanner` is installed (`brew install osv-scanner`); otherwise it is skipped. It reads
version 2's JSON, so a different version, output it cannot read, or a timeout is a suspicious finding, never a silent pass.
The scan reads only the files an agent reads first for instructions, so README prose about prompt injection is fine.
In those files it flags only a request to send data out, run remote code or switch off checks. Wording such as "ignore previous
instructions" and hidden characters are not findings by themselves (operator decision, 2026-11-23; see docs/research/).

## Presumptive blockers (from the skill)

- A file pushed from under 1000 lines to over 1000 lines
- Ad-hoc branching that tangles an existing flow
- Feature checks scattered across shared code
- Unnecessary wrappers, casts, or optionality
- Duplicated helpers, or logic in the wrong layer
- A plausible "code judo" simplification left on the table

## To decide

- [x] Trigger: GitHub Action on PR
- [x] Output: pass/fail status check, review in the job summary
- [ ] Output: PR review comments
- [x] Enforcement: `thermo-nuclear`, `ponytail-review`, `ux-laws` and `tests` are required checks on `main` (branch protection)
- [x] Deterministic lanes (`.github/workflows/static.yml`): `lint` (ruff errors only, mypy on the adapter, and `factory/qa/rules.py`: checks compiled from the systems cards) and `secrets` (gitleaks over the whole history). No Claude quota.
- [x] Failure loop: the adapter sends findings to a fresh builder, up to 2 fix rounds, then marks the run blocked in `HEARTBEAT.md` for a human
- [ ] Order relative to CI

## Kaizen report

`factory/qa/kaizen_report.py` reads the gate's results on the latest PRs (merged, or from a factory run) and the run
records in `.factory-logs`. It prints the pushes each check failed and how factory runs ended, then picks the check that
failed the most pushes and drafts a task to cut that rework, quoting its latest block reasons. With `--file` it opens
that proposal as an issue labeled `kaizen`, unless one is already open. Nothing runs until the operator approves it by
sending the task to the factory. After 10 more PRs, `--prs 10` shows whether the number moved.

## Break glass: when a merge breaks the gate itself

The gate runs `main`'s copy of the workflow and the review skills (`pull_request_target`). So a merged change that
breaks the gate (the workflow, a skill, the pinned `claude` CLI) also reviews its own revert, and the revert fails or
never reports. `enforce_admins` is on, so even the admin cannot merge past it. Use this only when every PR fails the same
check for a reason in the gate, not in the PR (its review says so, or the job errors before reviewing).

1. Open the revert: `gh pr create` from `git revert <bad commit>`, or the GitHub UI's Revert button.
2. Let admins bypass protection: `gh api -X DELETE repos/svensonlabs7/the-factory/branches/main/protection/enforce_admins`
3. Merge the revert as admin: `gh pr merge <revert PR> --squash --admin`
4. Restore protection at once: `gh api -X POST repos/svensonlabs7/the-factory/branches/main/protection/enforce_admins`
   and check it with `gh api repos/svensonlabs7/the-factory/branches/main/protection/enforce_admins --jq .enabled` (`true`).
5. Push an empty commit to any open PR, or rerun its checks, to confirm the gate passes again.
6. Write it down: an `open_incidents` note in `HEARTBEAT.md` while it lasts, and a row in `knowledge/systems/GAPS.md`
   for the cause, so it is fixed and does not recur (knowledge/systems/111-postmortems.md).

Only the revert goes through this way. Fix forward through the gate once it works again.
