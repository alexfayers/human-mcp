import pytest
from conftest import TASK, Agent, notified
from starlette.testclient import TestClient
from test_inbox import reply

from human_mcp.models import Alert
from human_mcp.store.store import Store

pytestmark = pytest.mark.anyio

LOG_IN = {
    "title": "Log in to the dashboard",
    "fields": [{"name": "ok", "label": "Done?", "kind": "yes_no"}],
}


async def file_chain(agent: Agent) -> tuple[str, str]:
    first = await agent.request(**LOG_IN)
    follow_up = await agent.request(after=first)
    return first, follow_up


async def test_follow_up_waits_until_the_task_it_follows_is_done(
    client: TestClient, agent: Agent
) -> None:
    first, follow_up = await file_chain(agent)
    assert (await agent("get_human_task", task_id=follow_up))["status"] == "waiting"
    assert TASK["title"] not in client.get("/").text

    reply(client, first, "done", **{"field:ok": "yes"}, text="Logged in")

    assert (await agent("get_human_task", task_id=follow_up))["status"] == "pending"
    assert "Follow-up to: Log in to the dashboard - yes · Logged in" in client.get("/").text


async def test_follow_up_that_waits_is_listed_as_waiting(agent: Agent) -> None:
    first, follow_up = await file_chain(agent)

    pending = (await agent("list_human_capabilities"))["pending"]

    assert {task["id"]: task["status"] for task in pending} == {
        first: "pending",
        follow_up: "waiting",
    }


async def test_follow_up_is_cancelled_when_the_task_it_follows_is_not_done(
    client: TestClient, agent: Agent
) -> None:
    first, follow_up = await file_chain(agent)
    after_follow_up = await agent.request(after=follow_up)

    reply(client, first, "cannot", text="No access")

    for task_id in (follow_up, after_follow_up):
        task = await agent("get_human_task", task_id=task_id)
        assert task["status"] == "cancelled"
        assert task["result_text"].startswith("Cancelled because the task it follows")


async def test_follow_up_to_a_group_waits_for_the_whole_group(
    client: TestClient, agent: Agent
) -> None:
    group = await agent.request(title="Review 2 PRs", items=[{"title": "PR 1"}, {"title": "PR 2"}])
    follow_up = await agent.request(after=group)
    [pr_1, pr_2] = [task["id"] for task in (await agent("get_human_task", task_id=group))["tasks"]]

    reply(client, pr_1, "done", text="Approved")
    assert (await agent("get_human_task", task_id=follow_up))["status"] == "waiting"
    reply(client, pr_2, "done", text="Approved")

    assert (await agent("get_human_task", task_id=follow_up))["status"] == "pending"


async def test_follow_up_must_name_an_existing_task(agent: Agent) -> None:
    assert "No task 'nope'" in await agent.refused(
        "request_human", **TASK | {"token": await agent.token(), "after": "nope"}
    )


async def test_human_is_not_alerted_to_a_follow_up_that_waits(store: Store) -> None:
    async with notified(store, "notify-send", "{title}") as (agent, commands):
        await file_chain(agent)

    assert commands == [["notify-send", LOG_IN["title"]]]


async def test_human_is_alerted_when_a_follow_up_is_released(agent: Agent, store: Store) -> None:
    first, follow_up = await file_chain(agent)
    store.take_alert(0)
    store.complete(first, "", answers={"ok": True})

    assert store.take_alert(0) == Alert(title=TASK["title"], task_id=follow_up)
