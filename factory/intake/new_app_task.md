New app: {title}
Build a new app from the request below. The repository is empty apart from the factory's QA gate.
--- request ---
{request}
--- end request ---

{review_standard}

Work in this order, all in this one change:
1. `CLAUDE.md`, the spec, before any code. Decide and pin the stack with exact versions, the folder structure, the test
   strategy (which tests, which runner, which command) and the constraints. Write constraints as commands, not
   suggestions, and label every list exhaustive or examples. Keep it short: later builders read it first.
2. `docs/why.md`: what the app is for, who it serves, and what was left out and why.
3. The smallest version of the app that meets the request, following `CLAUDE.md`, with tests of its behaviour.
4. `.factory/test.sh`: a bash script, run from the root of a fresh clone, that installs, builds and runs every test, and
   exits non-zero when any step fails (`set -euo pipefail`). The factory runs it on every PR and blocks the merge when
   it fails. Only the npm and PyPI registries are reachable.
5. Only if the app has pages a person opens in a browser, `.factory/preview.sh`: a bash script, run from the
   root of a fresh clone, that installs, builds and serves the app on `$HOST:$PORT` in the foreground, so the operator can
   open a PR before merging it. It needs no secrets or outside services (fill it with sample data), and answers requests
   for any hostname, so prefer the built app to a dev server.
6. `.factory/env.md`: the result of `bash .factory/test.sh`, with the last lines of its output. Its first line is exactly
   `Status: pass` when it passes, else `Status: fail: <why>`.
Do not add a CI workflow of your own; the factory's gate reviews every PR.
