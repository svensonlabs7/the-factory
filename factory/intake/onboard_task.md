Onboard the factory to this repository.
Do not change its application code, and do not build the request below yet.

The request that started this is here for context only: what the repository is for and, for a fork being rebuilt,
what will be kept or replaced.
--- request ---
{request}
--- end request ---

Describe only what git tracks (`git ls-files`). The factory has copied its own skills into `.claude/` for you, untracked;
they are not part of this repository.

Reviewers hold what you write to a code-review standard, and they read it as a stranger would: state each fact once, in
one place; do not list files that a later commit would make stale (name subsystems, not an inventory); and make every
reference point at something git tracks.

Make one commit with:
1. `.factory/env.md`: the exact commands that install the dependencies, build, and run the tests here, each followed by
   its result and the last lines of its output. Its first line is exactly `Status: pass` when the install and the tests
   pass, else `Status: fail: <why>`. A repository with nothing to install or test yet passes: write
   `Status: pass: nothing to build yet`. Only the npm and PyPI registries are reachable.
2. `CLAUDE.md`, short (keep whatever an existing CLAUDE.md says that is still true):
   - first line: `Scanned <today's date>, <the commit you started from>: <verdict>`, where the verdict is the free scan's, on
     the first line of `.git/factory/scan.txt`; add the model check's, from the `scan:` line after it
   - what the project is, in two sentences, and its stack with versions
   - how to build and test: the commands from `.factory/env.md`
   - conventions to match, each pointing at a file that shows it
   - domain terms, and files or folders not to touch
   - a text map: the subsystems and what each does, the main request paths through them, and the data stores
   - for a fork being rebuilt: what is kept, what is replaced, and why
For the map, run `node .claude/skills/floorplan/scripts/scan.mjs .`, then follow `.claude/skills/floorplan/SKILL.md` to
write `floorplan/architecture.json` and build the map. Do not commit `floorplan/`; it ignores itself.
