Onboard the factory to this repository.
Do not change its application code, and do not build the request below yet.

The request that started this is here for context only: what the repository is for and, for a fork being rebuilt,
what will be kept or replaced.
--- request ---
{request}
--- end request ---

Describe only what git tracks (`git ls-files`). The factory has copied its own skills into `.claude/` for you, untracked;
they are not part of this repository. Do not record scan results in the repository: the factory states them in the PR.

{review_standard}

Make one commit with:
1. `.factory/test.sh`: a bash script, run from the root of a fresh clone, that installs the dependencies, builds, and
   runs every test, and exits non-zero when any step fails (`set -euo pipefail`). The factory runs it on every PR and
   blocks the merge when it fails. A repository with nothing to test yet gets one that only says so. Only the npm and
   PyPI registries are reachable.
2. `.factory/env.md`: the result of `bash .factory/test.sh` here, with the last lines of its output. Its first line is
   exactly `Status: pass` when it passes, else `Status: fail: <why>`. With nothing to install or test yet, write
   `Status: pass: nothing to build yet`.
3. Only if the repository has pages a person opens in a browser, `.factory/preview.sh`: a bash script, run from the
   root of a fresh clone, that installs, builds and serves the app on `$HOST:$PORT` in the foreground, so the operator can
   open a PR before merging it. It needs no secrets or outside services (fill it with sample data), and answers requests
   for any hostname, so prefer the built app to a dev server.
4. `CLAUDE.md`, short (keep whatever an existing CLAUDE.md says that is still true):
   - what the project is, in two sentences, and its stack with versions
   - how to build and test: the commands in `.factory/test.sh`
   - conventions to match, each pointing at a file that shows it
   - domain terms, and files or folders not to touch
   - a text map: the subsystems and what each does, the main request paths through them, and the data stores
   - for a fork being rebuilt: what is kept, what is replaced, and why
For the map, run `node .claude/skills/floorplan/scripts/scan.mjs .`, then follow `.claude/skills/floorplan/SKILL.md` to
write `floorplan/architecture.json` and build the map. Do not commit `floorplan/`; it ignores itself.
