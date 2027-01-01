"""Grok Bot reviewing previews over one signed request (factory/intake/bot.py)."""
import json

from test_adapter import adapter, foreign, foreign_app, git, push_to_foreign, sign, wait_done  # noqa: F401
from test_previews import ORIGIN, preview, until  # noqa: F401
from test_verdicts import approve, calls, merging  # noqa: F401


def ask(client, headers=None, **fields):
    body = json.dumps(fields).encode()
    return client.post("/preview", content=body, headers=headers or sign(body))


def ready(client, run_id):
    assert ask(client, action="start", run_id=run_id).json()["state"] == "starting"
    until(client, run_id, "ready")
    return ask(client, action="state", run_id=run_id).json()["commit"]


def test_it_finds_tries_and_recommends_a_preview_and_the_operator_merges_it(merging, preview, tmp_path):  # noqa: F811
    _, client, run_id = preview
    assert ask(client, action="list").json() == {"waiting": [run_id]}
    commit = ready(client, run_id)
    assert commit == git(tmp_path / "remotes/acme/app.git", "rev-parse", f"factory/{run_id}")
    assert ask(client, action="recommend", run_id=run_id, commit=commit, comment="The title shows").status_code == 200
    assert not calls(tmp_path, "merge")
    assert ask(client, action="list").json() == {"waiting": []}
    assert client.get("/command/data").json()["runs"][0]["recommended"]["comment"] == "The title shows"
    page = client.get(f"/preview/{run_id}/state").json()
    assert (page["recommended"], page["tried"], page["no_merge"]) == ("The title shows", commit, "")
    assert approve(client, run_id, commit).status_code == 204
    assert ask(client, action="start", run_id=run_id).status_code == 409


def test_it_can_only_recommend_the_version_it_tried_and_has_to_say_what_it_checked(preview, tmp_path):  # noqa: F811
    _, client, run_id = preview
    head = git(tmp_path / "remotes/acme/app.git", "rev-parse", f"factory/{run_id}")
    assert ask(client, action="recommend", run_id=run_id, commit=head, comment="ok").status_code == 409  # never started
    ready(client, run_id)
    assert ask(client, action="recommend", run_id=run_id, commit="0" * 40, comment="ok").status_code == 409
    assert ask(client, action="recommend", run_id=run_id, commit=head, comment=" ").status_code == 422
    assert client.get(f"/preview/{run_id}/state").json()["recommended"] == ""


def test_a_send_back_drops_the_recommendation_and_the_fourth_waits_for_the_operator(preview):  # noqa: F811
    module, client, run_id = preview
    assert ask(client, action="recommend", run_id=run_id, commit=ready(client, run_id), comment="ok").status_code == 200
    for _ in range(module.verdicts.MAX_SEND_BACKS):
        assert ask(client, action="send_back", run_id=run_id, comment="make the title blue").json()["stage"] == "building"
        assert wait_done(client, run_id)["recommended"] is None
    assert "make the title blue" in client.get(f"/status/{run_id}").json()["request"]
    assert ask(client, action="send_back", run_id=run_id, comment="again").status_code == 409
    assert ask(client, action="list").json() == {"waiting": []}
    assert client.post(f"/preview/{run_id}/reject", json={"comment": "again"}, headers=ORIGIN).status_code == 204
    wait_done(client, run_id)


def test_only_a_fresh_signed_request_for_a_known_run_is_heard(preview):  # noqa: F811
    _, client, run_id = preview
    body = json.dumps({"action": "start", "run_id": run_id}).encode()
    assert ask(client, headers=sign(body, secret="wrong"), action="start", run_id=run_id).status_code == 401
    assert client.get(f"/preview/{run_id}/state").json()["state"] == "off"
    headers = sign(json.dumps({"action": "list"}).encode())
    assert [ask(client, headers=headers, action="list").status_code for _ in range(2)] == [200, 401]
    assert ask(client, action="state", run_id="00000000").status_code == ask(client, action="state").status_code == 404
    assert ask(client, action="merge", run_id=run_id).status_code == ask(client, action="state", run_id="../../etc").status_code == 422
    assert ask(client, action="list", task="a trigger body").status_code == 422
