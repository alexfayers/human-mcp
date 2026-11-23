from typing import Any

import pytest
from conftest import INBOX_URL, Agent, Clock, notified
from starlette.testclient import TestClient

from human_mcp.models import Alert
from human_mcp.store import Store

pytestmark = pytest.mark.anyio

REVIEWS = {
    "title": "Review 3 PRs",
    "needed": "Whether you approved it",
    "capability": "Review PRs in example/shop",
    "items": [
        {"title": f"PR {number}", "steps": f"```\ngh pr view {number}\n```"} for number in (1, 2, 3)
    ],
}


async def file_reviews(agent: Agent, **options: Any) -> tuple[str, list[str]]:
    token = await agent.token()
    group_id = (await agent("request_human", **REVIEWS | {"token": token} | options))["id"]
    group = await agent("get_human_task", task_id=group_id)
    return group_id, [task["id"] for task in group["tasks"]]


async def test_agent_hands_over_several_tasks_as_one_group(agent: Agent) -> None:
    group_id, _ = await file_reviews(agent)

    group = await agent("get_human_task", task_id=group_id)

    assert (group["title"], group["status"], group["needs_agent"]) == (
        "Review 3 PRs",
        "pending",
        False,
    )
    assert [task["title"] for task in group["tasks"]] == ["PR 1", "PR 2", "PR 3"]


@pytest.mark.parametrize("count", [1, 11])
async def test_group_needs_a_handful_of_items(agent: Agent, count: int) -> None:
    items = [{"title": f"PR {number}"} for number in range(count)]

    token = await agent.token()
    error = await agent.refused("request_human", **REVIEWS | {"items": items, "token": token})

    assert "items" in error


async def test_group_wakes_the_agent_once_every_task_is_answered(
    store: Store, agent: Agent
) -> None:
    group_id, (first, second, third) = await file_reviews(agent)
    store.complete(first, "Approved")
    store.decline(second, "cannot", "")

    assert not (await agent("wait_for_human", task_id=group_id))["needs_agent"]

    store.decline(third, "not_now", "The build is broken")
    group = await agent("wait_for_human", task_id=group_id)

    assert (group["status"], group["needs_agent"]) == ("done", True)
    assert [task["status"] for task in group["tasks"]] == ["done", "declined", "declined"]


async def test_group_answered_as_it_goes_wakes_the_agent_for_each_answer(
    store: Store, agent: Agent, clock: Clock
) -> None:
    group_id, (first, second, _) = await file_reviews(agent, as_answered=True)
    clock.now += 1

    store.complete(first, "Approved")
    assert (await agent("wait_for_human", task_id=group_id))["needs_agent"]
    assert not (await agent("wait_for_human", task_id=group_id))["needs_agent"]
    clock.now += 1

    store.complete(second, "Approved")
    assert (await agent("wait_for_human", task_id=group_id))["needs_agent"]


async def test_question_on_any_task_in_a_group_needs_the_agent(store: Store, agent: Agent) -> None:
    group_id, (_, second, _) = await file_reviews(agent)
    store.ask(second, "Which branch?")

    assert (await agent("wait_for_human", task_id=group_id))["status"] == "needs_info"

    replied = await agent("reply_to_human", task_id=second, text="main")
    assert (replied["id"], replied["status"]) == (group_id, "pending")


async def test_agent_withdraws_a_whole_group(store: Store, agent: Agent) -> None:
    group_id, (first, _, _) = await file_reviews(agent)
    store.complete(first, "Approved")

    group = await agent("cancel_human_task", task_id=group_id)

    assert [task["status"] for task in group["tasks"]] == ["done", "cancelled", "cancelled"]


async def test_human_is_alerted_once_for_a_group(store: Store) -> None:
    async with notified(store, "notify-send", "{title}", "{url}") as (agent, commands):
        _, (first, _, _) = await file_reviews(agent)

    assert commands == [["notify-send", "Review 3 PRs", f"{INBOX_URL}#{first}"]]


async def test_a_group_counts_as_one_task_in_a_shared_alert(agent: Agent, store: Store) -> None:
    _, (first, _, _) = await file_reviews(agent)
    await agent.request()

    assert store.take_alert(0) == Alert(title="Review 3 PRs and 1 more", task_id=first)


async def test_inbox_shows_each_task_with_its_group_and_place_in_it(
    client: TestClient, agent: Agent
) -> None:
    await file_reviews(agent, why="For the release")

    page = client.get("/").text

    assert '<div class="kind">Review 3 PRs · 2 of 3</div>' in page
    assert page.count("For the release") == 3
