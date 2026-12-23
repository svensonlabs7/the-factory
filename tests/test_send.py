import json
import subprocess
import sys
from pathlib import Path

import pytest

from factory.intake import send
from test_adapter import SECRET, adapter, foreign, wait_done  # noqa: F401  (fixtures)

BODY = "### Problem\n```\nnot this\n```\n\n### Proposed task\nTo approve, send this.\n\n```\nAdd a thing.\n\nThen test it.\n```\n\n### Measure\n```\nnor this\n```\n"
URL = "https://github.com/o/factory/issues/88"


@pytest.fixture
def run_send(adapter, tmp_path, monkeypatch, capsys):  # noqa: F811
    """Run send.py as the operator would, against the real adapter app: returns (exit message, output, runs, gh calls)."""
    module, _, client = adapter
    (tmp_path / ".env").write_text(f"FACTORY_WEBHOOK_SECRET={SECRET}\nFACTORY_OPERATORS=Someone, Operator\n")
    monkeypatch.chdir(tmp_path)

    def run(*argv, author="operator", body=BODY, answer="y", terminal=True, comment_fails=False):
        calls = []

        def gh(*args):
            calls.append(args)
            if args[0] == "issue" and comment_fails:
                raise RuntimeError("gh issue failed: HTTP 502")
            return json.dumps({"user": {"login": author}, "body": body, "html_url": URL}) if args[0] == "api" else ""

        def post(body, headers):
            response = client.post("/trigger", content=body, headers=headers)
            return response.status_code, response.text

        monkeypatch.setattr(send, "gh", gh)
        monkeypatch.setattr(send, "post", post)
        monkeypatch.setattr(sys, "argv", ["send.sh", *argv])
        monkeypatch.setattr(sys.stdin, "isatty", lambda: terminal, raising=False)
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
        monkeypatch.setattr("builtins.input", lambda prompt: answer)
        error = None
        try:
            send.main()
        except SystemExit as exc:
            error = exc.code
        out = capsys.readouterr()
        assert SECRET not in out.out + out.err + str(error)
        for queued in module._runs():
            wait_done(client, queued["run_id"])
        return error, out.out, module._runs(), calls

    return run


def test_a_task_is_signed_as_the_adapter_checks_and_its_run_id_printed(run_send):
    error, out, [run], calls = run_send("Fix the typo")
    assert error is None
    assert (run["task"], run["repo"], run["closes"]) == ("Fix the typo", None, None)
    assert f"Queued as run {run['run_id']}" in out and f"/status/{run['run_id']}" in out
    assert calls == []


def test_an_operators_issue_sends_its_proposed_task_and_the_pr_closes_it(run_send, tmp_path):
    error, out, [run], calls = run_send("--issue", "88")
    assert error is None
    assert run["task"] == "Add a thing.\n\nThen test it."
    assert "Add a thing.\n\nThen test it." in out
    assert calls[1:] == [("issue", "comment", URL, "--body", f"Sent to the factory as run `{run['run_id']}`.")]
    assert "\n\nCloses #88" in (tmp_path / "gh-state" / "body").read_text()


def test_a_strangers_issue_is_refused(run_send):
    error, _, runs, _ = run_send("--issue", "88", author="stranger")
    assert "stranger, who is not in FACTORY_OPERATORS" in error and runs == []


def test_an_empty_allowlist_allows_nobody(run_send, tmp_path):
    (tmp_path / ".env").write_text(f"FACTORY_WEBHOOK_SECRET={SECRET}\n")
    error, _, runs, _ = run_send("--issue", "88")
    assert "not in FACTORY_OPERATORS" in error and runs == []


def test_an_issue_without_a_proposed_task_is_refused(run_send):
    error, _, runs, _ = run_send("--issue", "88", body="### Proposed task\nnone yet\n\n### Measure\n```\nnot a task\n```\n")
    assert "no code block" in error and runs == []


def test_nothing_is_sent_without_a_yes(run_send):
    error, _, runs, _ = run_send("Fix the typo", answer="")
    assert error == "send: not sent" and runs == []


def test_hidden_characters_in_a_task_are_shown(run_send):
    _, out, _, _ = run_send("safe\x1b[2K\rrm\u202e", answer="n")
    assert "safe\\x1b[2K\\rrm\\u202e" in out


def test_a_refusal_by_the_adapter_is_reported(run_send):
    error, _, runs, _ = run_send("Fix the typo", "--repo", "not/allowed")
    assert "refused it (403)" in error and runs == []


def test_a_failed_comment_still_reports_the_queued_run(run_send):
    error, out, [run], _ = run_send("--issue", "88", comment_fails=True)
    assert "the run is queued" in error and run["run_id"] in out


def test_the_script_refuses_without_a_terminal():
    script = Path(__file__).resolve().parents[1] / "factory/intake/send.sh"
    done = subprocess.run([script, "Fix the typo"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    assert done.returncode == 1 and "confirm the task at a terminal" in done.stderr


def test_closes_is_refused_for_another_repo(foreign, adapter):  # noqa: F811
    _, _, client = adapter
    body = json.dumps({"task": "t", "repo": "acme/app", "closes": 88}).encode()
    assert client.post("/trigger", content=body, headers=send.sign(body, SECRET)).status_code == 422
