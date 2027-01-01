"""The live feed: what factory/build/steps.py writes for each event the agent sends."""
import json

from factory.build.steps import recorder


class ACPToolCallEvent:  # the fields of the SDK's event (openhands-sdk 1.73.1) that the feed reads
    def __init__(self, **fields):
        self.__dict__ = {"tool_call_id": "t1", "title": "Edit /workspace/project/src/app.py", "tool_kind": "edit", "status": "completed", "content": None, **fields}


def lines_for(tmp_path, *events):
    path = tmp_path / "run.steps.jsonl"
    record = recorder(path, "/workspace/project")
    for event in events:
        record(event)
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_an_edit_is_recorded_with_its_file_and_changed_lines(tmp_path):
    diff = {"type": "diff", "path": "/workspace/project/src/app.py", "old_text": "a\nb\n", "new_text": "a\nc\nd\n"}
    [line] = lines_for(tmp_path, ACPToolCallEvent(content=[{"type": "content"}, diff]))
    assert line.pop("time") > 0
    assert line == {"id": "t1", "kind": "edit", "status": "completed", "title": "Edit src/app.py", "path": "src/app.py",
                    "added": 2, "removed": 1, "lines": ["-b", "+c", "+d"]}


def test_a_new_file_counts_every_line_as_added(tmp_path):
    diff = {"type": "diff", "path": "/workspace/project/new.py", "oldText": None, "newText": "\n".join("x" * 500 for _ in range(20))}
    [line] = lines_for(tmp_path, ACPToolCallEvent(content=[diff]))
    assert (line["added"], line["removed"], len(line["lines"]), len(line["lines"][0])) == (20, 0, 8, 160)


def test_only_tool_calls_are_recorded_and_a_bad_event_does_not_raise(tmp_path):
    assert lines_for(tmp_path, object(), ACPToolCallEvent(title=None)) == []
