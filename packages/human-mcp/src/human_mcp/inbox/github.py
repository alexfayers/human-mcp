import json
from collections.abc import Awaitable, Callable
from datetime import datetime
from itertools import groupby
from typing import Any, Literal

import anyio

from human_mcp.store.store import Store, WatchedPr

PR_POLL_SECONDS = 300
PAGE_SIZE = 100

Fetch = Callable[[str], Awaitable[Any]]
Outcome = tuple[Literal["done", "cancelled"], str]


class GitHubError(Exception):
    pass


async def gh_fetch(path: str) -> Any:
    try:
        result = await anyio.run_process(["gh", "api", path], check=False)
    except FileNotFoundError as error:
        raise GitHubError("Install gh to close PR tasks by themselves.") from error
    if result.returncode:
        problem = result.stderr.decode().strip()
        if "gh auth login" in problem:
            raise GitHubError("Run gh auth login to close PR tasks by themselves.")
        raise GitHubError(f"Can't check {path} on GitHub: {problem or result.returncode}")
    return json.loads(result.stdout)


def api_path(pr: str) -> str:
    owner, repo, _, number = pr.removeprefix("https://github.com/").split("/")
    return f"repos/{owner}/{repo}/pulls/{number}"


def outcome(
    task: WatchedPr, pull: dict[str, Any], reviews: list[Any], login: str
) -> Outcome | None:
    if pull["merged_at"]:
        return "done", f"{task.pr} was merged."
    if pull["state"] == "closed":
        return "cancelled", f"{task.pr} was closed without merging."
    if task.done_when == "ready":
        return None if pull["draft"] else ("done", f"You marked {task.pr} ready for review.")
    mine = [
        review
        for review in reviews
        if review["user"]["login"] == login
        and review["submitted_at"]
        and datetime.fromisoformat(review["submitted_at"]).timestamp() > task.created_at
    ]
    if not mine:
        return None
    state = mine[-1]["state"].lower().replace("_", " ")
    return "done", f"You reviewed {task.pr}: {state}."


class PrWatcher:
    def __init__(
        self,
        store: Store,
        fetch: Fetch = gh_fetch,
        sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
    ) -> None:
        self.problem: str | None = None
        self._store = store
        self._fetch = fetch
        self._sleep = sleep
        self._login: str | None = None

    async def check(self) -> None:
        tasks = sorted(self._store.watched_prs(), key=lambda task: task.pr)
        problems = []
        for pr, on_pr in groupby(tasks, key=lambda task: task.pr):
            try:
                await self._check_pr(pr, list(on_pr))
            except Exception as error:
                self._login = None
                problems.append(
                    str(error)
                    if isinstance(error, GitHubError)
                    else f"Can't check GitHub: {error!r}"
                )
        self.problem = problems[0] if problems else None

    async def run(self) -> None:
        while True:
            await self.check()
            await self._sleep(PR_POLL_SECONDS)

    async def _fetch_reviews(self, path: str) -> list[Any]:
        reviews: list[Any] = []
        page = 1
        while len(reviews) == (page - 1) * PAGE_SIZE:
            reviews += await self._fetch(f"{path}/reviews?per_page={PAGE_SIZE}&page={page}")
            page += 1
        return reviews

    async def _check_pr(self, pr: str, tasks: list[WatchedPr]) -> None:
        path = api_path(pr)
        pull = await self._fetch(path)
        reviewed = any(task.done_when == "reviewed" for task in tasks)
        reviews = await self._fetch_reviews(path) if reviewed else []
        if reviewed and self._login is None:
            self._login = str((await self._fetch("user"))["login"])
        for task in tasks:
            if found := outcome(task, pull, reviews, self._login or ""):
                self._store.close_by_pr(task.task_id, *found)
