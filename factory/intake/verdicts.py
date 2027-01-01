"""What the requester says after trying a preview: approve, which merges the commit they tried in a repo the operator opted in
(FACTORY_MERGE_REPOS), or send it back with a comment, which starts another pass on the same PR."""
import threading
from typing import Callable, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from factory.intake import dashboard
from factory.intake.previews import own_page


MAX_SEND_BACKS = 3  # Grok Bot's, per PR, so it and the builder cannot go around forever; the operator has no limit


def bot_may_send_back(run: dict) -> bool:
    return run.get("bot_send_backs", 0) < MAX_SEND_BACKS


class Approval(BaseModel):
    commit: str


class Rejection(BaseModel):
    comment: str = Field(max_length=4000)


class Verdicts:
    def __init__(self, load: Callable[[str], Optional[dict]], tried: Callable[[str], str], gh: Callable[..., str], merge_repos: set[str],
                 in_flight: tuple[str, ...], merged: Callable[[dict, str], None], send_back: Callable[[dict, str, bool], None],
                 recommended: Callable[[dict, dict], None],
                 without_secrets: Callable[[str], str]):
        self._load, self._tried, self._gh, self._merge_repos, self._in_flight = load, tried, gh, merge_repos, in_flight
        self._merged, self._send_back, self._recommended, self._without_secrets = merged, send_back, recommended, without_secrets
        self._lock = threading.Lock()  # one verdict at a time, so a second click finds what the first one did

    def status(self, run: dict) -> dict:
        """`stage` says whether a verdict is still wanted. `tried` is the commit an approval would merge, and `no_merge` why it cannot."""
        if run["status"] in self._in_flight:
            stage = "building"
        elif run.get("merged_at"):
            stage = "merged"
        elif not run.get("pr_url"):
            stage = "none"
        else:
            pr = dashboard.pr_state(run["pr_url"], self._gh)  # None when GitHub cannot be read: the merge itself then decides
            stage = {"MERGED": "merged", "CLOSED": "closed"}.get(pr["state"] if pr else "", "open")
        bot = run.get("recommended") or {}
        backed = bool(bot) and bot["commit"] == run.get("head")  # a recommendation stands only for the version it was about
        tried = bot["commit"] if backed else self._tried(run["run_id"])
        no_merge = self._unfit(run, tried)
        if run["status"] == "completed" and run.get("repo") not in self._merge_repos:
            no_merge = "Merging from this page is off for this repo. If the app is right, merge the PR on GitHub."
        return {"stage": stage, "tried": tried, "no_merge": no_merge, "recommended": bot["comment"] if backed else ""}

    def _unfit(self, run: dict, tried: str) -> str:
        """Why nobody can vouch for `tried` yet, or ""."""
        if run["status"] != "completed":
            return f"It can't be merged, because its reviews have not passed: {run.get('blocking_reason') or run.get('error') or run['status']}."
        if not tried:
            return "Start the preview and try the app before you approve it."
        if tried != run.get("head"):  # `head` is the commit the gate passed
            return "The PR has changed since its reviews passed, so merge it on GitHub."
        return ""

    def _open(self, run_id: str) -> tuple[dict, dict]:
        if not (run := self._load(run_id)):
            raise HTTPException(status_code=404, detail="Run not found")
        status = self.status(run)
        if status["stage"] != "open":
            raise HTTPException(status_code=409, detail="This PR is no longer waiting for an answer.")
        return run, status

    def approve(self, run_id: str, commit: str) -> None:
        with self._lock:
            run, status = self._open(run_id)
            if status["no_merge"]:
                raise HTTPException(status_code=409, detail=status["no_merge"])
            if commit != status["tried"]:
                raise HTTPException(status_code=409, detail="The preview has changed since you opened this page. Try the app again.")
            try:
                # GitHub merges only this commit, and only if the branch's required checks pass.
                self._gh("pr", "merge", run["pr_url"], "--squash", "--match-head-commit", commit)
            except RuntimeError as exc:
                raise HTTPException(status_code=502, detail=f"GitHub did not merge it: {str(exc)[-300:]}")
            self._merged(run, commit)

    def recommend(self, run_id: str, commit: str, comment: str) -> None:
        """Grok Bot's approval: kept with the run for the operator, who merges."""
        if not (comment := comment.strip()):
            raise HTTPException(status_code=422, detail="Say what you checked.")
        with self._lock:
            run, _ = self._open(run_id)
            tried = self._tried(run_id)
            if reason := self._unfit(run, tried):
                raise HTTPException(status_code=409, detail=reason)
            if commit != tried:
                raise HTTPException(status_code=409, detail="That is not the version the preview ran. Read its state and try the app again.")
            self._recommended(run, {"commit": commit, "comment": comment})

    def reject(self, run_id: str, comment: str, by_bot: bool = False) -> None:
        if not (comment := comment.strip()):
            raise HTTPException(status_code=422, detail="Say what should change.")
        if not self._without_secrets(comment):  # it goes into the PR description
            raise HTTPException(status_code=422, detail="Your comment looks like it holds a password or key. Take it out and send it again.")
        with self._lock:
            run, _ = self._open(run_id)
            if by_bot and not bot_may_send_back(run):
                raise HTTPException(status_code=409, detail=f"You have sent this PR back {MAX_SEND_BACKS} times, so it waits for the operator now.")
            self._send_back(run, comment, by_bot)


def routes(verdicts: Verdicts) -> APIRouter:
    router = APIRouter(dependencies=[Depends(own_page)])

    @router.post("/preview/{run_id}/approve", status_code=204)
    def approve(run_id: str, approval: Approval):
        verdicts.approve(run_id, approval.commit)

    @router.post("/preview/{run_id}/reject", status_code=204)
    def reject(run_id: str, rejection: Rejection):
        verdicts.reject(run_id, rejection.comment)

    return router
