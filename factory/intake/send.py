"""Sign a task and send it to the local adapter (run it through send.sh). The operator sees the exact task and confirms
it at a terminal first, so an edited issue cannot slip in another task and the autonomous loop cannot send one."""

import argparse
import hashlib
import hmac
import http.client
import json
import os
import re
import subprocess
import sys
import time

from dotenv import dotenv_values

ADAPTER = ("127.0.0.1", 7654)
TIMEOUT = 30  # seconds for the adapter, and for each gh call
GH_BIN = os.environ.get("GH_BIN", "gh")
# The first fenced block under the "Proposed task" heading, before any other heading.
PROPOSED_TASK = re.compile(r"^#+ Proposed task[ \t]*\n(?:(?!#|```)[^\n]*\n)*(`{3,})[^`\n]*\n(.*?)^\1[ \t]*$", re.M | re.S)


def sign(body: bytes, secret: str) -> dict[str, str]:
    """The headers webhook_adapter._authenticate checks: an HMAC over "<timestamp>.<body>"."""
    timestamp = str(int(time.time()))
    digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return {"Content-Type": "application/json", "X-Factory-Timestamp": timestamp, "X-Hub-Signature-256": f"sha256={digest}"}


def post(body: bytes, headers: dict[str, str]) -> tuple[int, str]:
    connection = http.client.HTTPConnection(*ADAPTER, timeout=TIMEOUT)
    connection.request("POST", "/trigger", body, headers)
    response = connection.getresponse()
    return response.status, response.read().decode(errors="replace")


def gh(*args: str) -> str:
    done = subprocess.run([GH_BIN, *args], capture_output=True, text=True, timeout=TIMEOUT)
    if done.returncode:
        raise RuntimeError(f"gh {args[0]} failed: {done.stderr.strip()}")
    return done.stdout


def issue_task(number: int, operators: str) -> tuple[str, str]:
    """The issue's proposed task and its URL. Anyone can open an issue on a public repo, so its author must be in
    `operators` (FACTORY_OPERATORS); an empty list allows nobody."""
    issue = json.loads(gh("api", f"repos/{{owner}}/{{repo}}/issues/{number}"))
    author = issue["user"]["login"]
    if author.lower() not in {name.strip().lower() for name in operators.split(",")}:
        sys.exit(f"send: issue #{number} was opened by {author}, who is not in FACTORY_OPERATORS in .env")
    found = PROPOSED_TASK.search((issue["body"] or "").replace("\r\n", "\n"))
    if not found:
        sys.exit(f'send: issue #{number} has no code block under a "Proposed task" heading')
    return found[2].strip(), issue["html_url"]


def visible(text: str) -> str:
    """`text` with control and invisible characters escaped, so nothing in it can hide from the operator."""
    return "".join(c if c.isprintable() or c == "\n" else ascii(c)[1:-1] for c in text)


def main() -> None:
    parser = argparse.ArgumentParser(prog="send.sh", description="Send a task to the factory.")
    parser.add_argument("task", nargs="?", help="the task, word for word")
    parser.add_argument("--repo", help="owner/name to build for, instead of this repo")
    parser.add_argument("--issue", type=int, help="send this issue's proposed task; its PR closes the issue")
    args = parser.parse_args()
    if (args.task is None) == (args.issue is None):
        parser.error("give a task or --issue, not both")
    if args.issue and args.repo:
        parser.error("--issue sends a task for this repo, so it takes no --repo")
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        sys.exit("send: a person has to confirm the task at a terminal, and this is not one")

    env = dotenv_values(".env")
    secret = env.get("FACTORY_WEBHOOK_SECRET")
    if not secret:
        sys.exit("send: FACTORY_WEBHOOK_SECRET is not set in .env")
    task, url = issue_task(args.issue, env.get("FACTORY_OPERATORS") or "") if args.issue else (args.task, "")
    if not task.strip():
        sys.exit("send: the task is empty")

    print(f"Task for {args.repo or 'this repo'}{f', from {url}' if url else ''}:\n\n{visible(task)}\n")
    if input("Send it? [y/N] ").strip().lower() not in ("y", "yes"):
        sys.exit("send: not sent")

    payload = {"task": task, **({"repo": args.repo} if args.repo else {}), **({"closes": args.issue} if args.issue else {})}
    body = json.dumps(payload).encode()
    try:
        status, answer = post(body, sign(body, secret))
    except OSError as exc:
        sys.exit(f"send: no answer from the adapter ({exc}). Check http://{ADAPTER[0]}:{ADAPTER[1]}/command before sending again")
    if status != 202:
        sys.exit(f"send: the adapter refused it ({status}): {answer}")
    run_id = json.loads(answer)["run_id"]
    print(f"Queued as run {run_id}. Check it with: curl -s http://{ADAPTER[0]}:{ADAPTER[1]}/status/{run_id}")
    if url:
        try:
            gh("issue", "comment", url, "--body", f"Sent to the factory as run `{run_id}`.")
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            sys.exit(f"send: the run is queued, but its id could not be commented on the issue ({exc})")


if __name__ == "__main__":
    main()
