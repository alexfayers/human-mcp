from collections.abc import Callable
from typing import Any

import pytest
from conftest import TASK, Agent, Clock
from starlette.testclient import TestClient

from human_mcp.inbox.app import create_app
from human_mcp.inbox.github import PAGE_SIZE, GitHubError, PrWatcher
from human_mcp.store.store import Store

pytestmark = pytest.mark.anyio

PR = "https://github.com/ada/shop/pull/7"
PULL = "repos/ada/shop/pulls/7"
REVIEWS = f"{PULL}/reviews?per_page={PAGE_SIZE}&page=1"
REVIEWS_PAGE_2 = f"{PULL}/reviews?per_page={PAGE_SIZE}&page=2"


class GitHub:
    def __init__(self, **replies: Any) -> None:
        self.replies: dict[str, Any] = {"user": {"login": "ada"}, PULL: open_pull()} | replies
        self.calls: list[str] = []

    async def __call__(self, path: str) -> Any:
        self.calls.append(path)
        reply = self.replies[path]
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def client_with(store: Store) -> Callable[[PrWatcher], TestClient]:
    return lambda watcher: TestClient(
        create_app(store, watcher=watcher), base_url="http://127.0.0.1"
    )


def open_pull(**changes: Any) -> dict[str, Any]:
    return {"draft": True, "state": "open", "merged_at": None} | changes


def review(login: str, state: str, submitted_at: str) -> dict[str, Any]:
    return {"user": {"login": login}, "state": state, "submitted_at": submitted_at}


async def test_task_closes_when_its_pr_is_marked_ready(store: Store, agent: Agent) -> None:
    task_id = await agent.request(pr=PR, pr_done_when="ready")
    github = GitHub()
    watcher = PrWatcher(store, github)
    await watcher.check()
    assert (await agent("get_human_task", task_id=task_id))["status"] == "pending"

    github.replies[PULL] = open_pull(draft=False)
    await watcher.check()

    task = await agent("get_human_task", task_id=task_id)
    assert task["status"] == "done"
    assert task["result_text"] == f"Closed by itself: You marked {PR} ready for review."


async def test_task_closes_when_the_human_reviews_its_pr(store: Store, agent: Agent) -> None:
    task_id = await agent.request(pr=PR)
    github = GitHub(**{REVIEWS: [review("ada", "APPROVED", "1970-01-01T00:00:01Z")]})

    await PrWatcher(store, github).check()

    task = await agent("get_human_task", task_id=task_id)
    assert task["result_text"] == f"Closed by itself: You reviewed {PR}: approved."


async def test_a_review_on_a_later_page_closes_the_task(store: Store, agent: Agent) -> None:
    task_id = await agent.request(pr=PR)
    other = review("bob", "APPROVED", "1970-01-01T00:00:01Z")
    mine = review("ada", "APPROVED", "1970-01-01T00:00:02Z")
    github = GitHub(**{REVIEWS: [other] * PAGE_SIZE, REVIEWS_PAGE_2: [mine]})

    await PrWatcher(store, github).check()

    assert (await agent("get_human_task", task_id=task_id))["status"] == "done"


async def test_an_older_or_other_review_leaves_the_task_open(
    store: Store, agent: Agent, clock: Clock
) -> None:
    clock.now = 10
    task_id = await agent.request(pr=PR)
    older = review("ada", "APPROVED", "1970-01-01T00:00:05Z")
    other = review("bob", "APPROVED", "1970-01-01T00:00:20Z")

    await PrWatcher(store, GitHub(**{REVIEWS: [older, other]})).check()

    assert (await agent("get_human_task", task_id=task_id))["status"] == "pending"


async def test_merged_pr_closes_the_task_and_a_closed_one_cancels_it(
    store: Store, agent: Agent
) -> None:
    other = "https://github.com/ada/shop/pull/8"
    merged = await agent.request(pr=PR, pr_done_when="ready")
    closed = await agent.request(pr=other)
    follow_up = await agent.request(after=closed)
    github = GitHub(
        **{
            PULL: open_pull(merged_at="2026-11-23T10:00:00Z", state="closed"),
            "repos/ada/shop/pulls/8": open_pull(state="closed"),
            "repos/ada/shop/pulls/8/reviews?per_page=100&page=1": [],
        }
    )

    await PrWatcher(store, github).check()

    assert (await agent("get_human_task", task_id=merged))["status"] == "done"
    assert (await agent("get_human_task", task_id=closed))["status"] == "cancelled"
    assert (await agent("get_human_task", task_id=follow_up))["status"] == "cancelled"


async def test_each_pr_is_fetched_once_per_round(store: Store, agent: Agent) -> None:
    await agent.request(pr=PR, pr_done_when="ready")
    await agent.request(pr=PR, pr_done_when="ready")
    github = GitHub()

    await PrWatcher(store, github).check()

    assert github.calls == [PULL]


async def test_reviews_are_fetched_only_for_review_tasks(store: Store, agent: Agent) -> None:
    await agent.request(pr=PR, pr_done_when="ready")
    await agent.request(pr=PR)
    github = GitHub(**{REVIEWS: []})

    await PrWatcher(store, github).check()

    assert github.calls == [PULL, REVIEWS, "user"]


async def test_inbox_says_when_it_cannot_check_github(
    store: Store, agent: Agent, client_with: Callable[[PrWatcher], TestClient]
) -> None:
    task_id = await agent.request(pr=PR, pr_done_when="ready")
    github = GitHub(**{PULL: GitHubError("Run gh auth login to close PR tasks by themselves.")})
    watcher = PrWatcher(store, github)

    await watcher.check()
    assert "Run gh auth login" in client_with(watcher).get("/").text
    assert (await agent("get_human_task", task_id=task_id))["status"] == "pending"

    github.replies[PULL] = open_pull()
    await watcher.check()
    assert "Run gh auth login" not in client_with(watcher).get("/").text


async def test_a_pr_that_cannot_be_checked_does_not_stop_the_others(
    store: Store, agent: Agent
) -> None:
    other = "https://github.com/ada/shop/pull/8"
    broken = await agent.request(pr=PR, pr_done_when="ready")
    healthy = await agent.request(pr=other, pr_done_when="ready")
    github = GitHub(
        **{PULL: GitHubError("Can't check PR 7."), "repos/ada/shop/pulls/8": open_pull(draft=False)}
    )
    watcher = PrWatcher(store, github)

    await watcher.check()

    assert (await agent("get_human_task", task_id=broken))["status"] == "pending"
    assert (await agent("get_human_task", task_id=healthy))["status"] == "done"
    assert watcher.problem == "Can't check PR 7."


async def test_an_odd_github_reply_shows_as_the_problem(store: Store, agent: Agent) -> None:
    await agent.request(pr=PR, pr_done_when="ready")
    watcher = PrWatcher(store, GitHub(**{PULL: {"message": "Not Found"}}))

    await watcher.check()

    assert watcher.problem == "Can't check GitHub: KeyError('merged_at')"


async def test_human_answer_wins_over_a_later_pr_change(
    store: Store, agent: Agent, client: TestClient
) -> None:
    task_id = await agent.request(pr=PR, pr_done_when="ready")
    client.post(f"/tasks/{task_id}", data={"action": "done", "text": "Done by hand"})

    await PrWatcher(store, GitHub(**{PULL: open_pull(draft=False)})).check()

    assert (await agent("get_human_task", task_id=task_id))["result_text"] == "Done by hand"


async def test_each_item_watches_its_own_pr(store: Store, agent: Agent) -> None:
    other = "https://github.com/ada/shop/pull/8"
    group = await agent.request(
        title="Review PRs",
        pr_done_when="ready",
        items=[{"title": "Shop 7", "pr": PR}, {"title": "Shop 8", "pr": other}],
    )
    github = GitHub(**{"repos/ada/shop/pulls/8": open_pull(draft=False)})

    await PrWatcher(store, github).check()

    [first, second] = (await agent("get_human_task", task_id=group))["tasks"]
    assert (first["status"], second["status"]) == ("pending", "done")


async def test_request_rejects_a_pr_that_is_not_a_pull_url(agent: Agent) -> None:
    token = await agent.token()
    error = await agent.refused(
        "request_human", **TASK, token=token, pr="https://example.com/ada/shop/pull/7"
    )

    assert (
        "pr\n  String should match pattern '^https://github\\.com/[\\w.-]+/[\\w.-]+/pull/\\d+$'"
        in error
    )


async def test_card_says_the_task_closes_by_itself(agent: Agent, client: TestClient) -> None:
    await agent.request(pr=PR, pr_done_when="ready")

    page = client.get("/").text

    assert f'Closes by itself once you mark it ready: <a href="{PR}" class="agent-link"' in page


async def test_inbox_daemon_watches_the_prs(store: Store, agent: Agent) -> None:
    task_id = await agent.request(pr=PR, pr_done_when="ready")
    watcher = PrWatcher(store, GitHub(**{PULL: open_pull(draft=False)}))

    with TestClient(create_app(store, watcher=watcher)):
        pass

    assert (await agent("get_human_task", task_id=task_id))["status"] == "done"
