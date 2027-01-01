"""Grok Bot's way to review previews: one signed POST /preview. It starts a preview, sends it back with a comment, or recommends
approving the version it tried. A recommendation shows on the preview page, where the operator still merges."""
from typing import Awaitable, Callable, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from factory.intake import previews, verdicts

MAX_SEND_BACKS = 3  # per PR, so the bot and the builder cannot go around forever; the operator can still send it back


class Ask(BaseModel):
    model_config = ConfigDict(extra="forbid")  # so a signed /trigger body can never pass for one of these
    action: Literal["list", "state", "start", "recommend", "send_back"]
    run_id: str = Field(default="", pattern=r"^([0-9a-f]{8})?$")
    commit: str = ""
    comment: str = Field(default="", max_length=4000)


def routes(signed: Callable[[Request], Awaitable[bytes]], runs: Callable[[], list[dict]], load: Callable[[str], Optional[dict]],
           running: previews.Previews, answers: verdicts.Verdicts) -> APIRouter:
    """`signed` returns the body of a request signed like /trigger's, and refuses any other."""
    router = APIRouter()

    async def ask(request: Request) -> Ask:
        try:
            return Ask.model_validate_json(await signed(request))
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=exc.errors(include_url=False, include_context=False, include_input=False))

    def state(run: dict) -> dict:
        return {
            "run_id": run["run_id"], "repo": run.get("repo"), "task": run.get("request") or run["task"], "pr_url": run.get("pr_url"),
            **answers.status(run), **running.status(run["run_id"]), "commit": running.tried(run["run_id"]),  # in full: an answer has to name it
        }

    def waiting(run: dict) -> bool:
        return bool(run.get("status") == "completed" and run.get("preview") and run.get("pr_url") and not run.get("merged_at")
                    and run.get("bot_send_backs", 0) < MAX_SEND_BACKS)

    def wanted(status: dict) -> bool:
        return status["stage"] == "open" and not status["recommended"]

    @router.post("/preview")  # a plain def, because the answers read GitHub and the disk
    def act(asked: Ask = Depends(ask)):
        if asked.action == "list":
            return {"waiting": [run["run_id"] for run in runs() if waiting(run) and wanted(answers.status(run))]}
        if not asked.run_id or not (run := load(asked.run_id)):
            raise HTTPException(status_code=404, detail="Run not found")
        if asked.action == "start":
            if answers.status(run)["stage"] != "open":
                raise HTTPException(status_code=409, detail="This PR is not waiting for an answer.")
            if not running.start(run):
                raise HTTPException(status_code=409, detail="A build is running")
        elif asked.action == "recommend":
            answers.recommend(asked.run_id, asked.commit, asked.comment)
        elif asked.action == "send_back":
            sent = run.get("bot_send_backs", 0)
            if sent >= MAX_SEND_BACKS:
                raise HTTPException(status_code=409, detail=f"You have sent this PR back {sent} times, so it waits for the operator now.")
            answers.reject(asked.run_id, asked.comment, bot_send_backs=sent + 1)
        return state(load(asked.run_id) or run)

    return router
