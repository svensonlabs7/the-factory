/poteto-mode {user_task}

Follow the ponytail skill: the smallest change that fully solves the task.
Before you change any code, write your plan to .git/factory/plan.md: the files you will touch, your approach, what you will not change, and how you will verify it. No placeholders.
When you are done, write .git/factory/guide.md: a checklist of the requirements you covered, what remains, and how to run and test the change.
If either file already exists, update it. They are never committed; the factory puts them in the PR description for the reviewers.
If factory/qa/route.py exists, run `python3 factory/qa/route.py` before you commit and handle every item it prints whose "Block if" is true for your change.
If the repository has a `.factory/` folder, the factory blocks your change unless `.factory/test.sh` is in it and passes on a fresh clone: a bash script, run from the root, that installs the dependencies, builds, runs every test and exits non-zero when any step fails (`set -euo pipefail`). Add it if it is missing. A `.factory/preview.sh` serves only the app's own files, never the whole repository.
You are in a git repository on branch {branch}. When you are done, run: git add -A && git commit -m "factory: {run_id}"
Do not push or open a PR, and skip any playbook step that does. The factory publishes your branch.
