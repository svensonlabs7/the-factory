New app: {title}
Build a new app from the request below. The repository is empty apart from the factory's QA gate.
--- request ---
{request}
--- end request ---

Reviewers hold what you write to a code-review standard, and they read it as a stranger would: state each fact once, in
one place; do not list files that a later commit would make stale (name subsystems, not an inventory); and make every
reference point at something git tracks.

Work in this order, all in this one change:
1. `CLAUDE.md`, the spec, before any code. Decide and pin the stack with exact versions, the folder structure, the test
   strategy (which tests, which runner, which command) and the constraints. Write constraints as commands, not
   suggestions, and label every list exhaustive or examples. Keep it short: later builders read it first.
2. `docs/why.md`: what the app is for, who it serves, and what was left out and why.
3. The smallest version of the app that meets the request, following `CLAUDE.md`, with tests of its behaviour.
4. `.factory/env.md`: the exact commands that install, build and run the tests, each followed by its result and the
   last lines of its output. Its first line is exactly `Status: pass` when the install and the tests pass, else
   `Status: fail: <why>`. Only the npm and PyPI registries are reachable.
Do not add a CI workflow of your own; the factory's gate reviews every PR.
