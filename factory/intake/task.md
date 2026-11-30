/poteto-mode {user_task}

Follow the ponytail skill: the smallest change that fully solves the task.
Before you change any code, write your plan to .git/factory/plan.md: the files you will touch, your approach, what you will not change, and how you will verify it. No placeholders.
When you are done, write .git/factory/guide.md: a checklist of the requirements you covered, what remains, and how to run and test the change.
If either file already exists, update it. They are never committed; the factory puts them in the PR description for the reviewers.
If factory/qa/route.py exists, run `python3 factory/qa/route.py` before you commit and handle every item it prints whose "Block if" is true for your change.
You are in a git repository on branch {branch}. When you are done, run: git add -A && git commit -m "factory: {run_id}"
Do not push or open a PR, and skip any playbook step that does. The factory publishes your branch.
