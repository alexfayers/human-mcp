import json

import pytest
from conftest import SCREENSHOT, Agent, Clock
from starlette.testclient import TestClient
from test_groups import file_reviews

from human_mcp.report import DECLINED
from human_mcp.store.store import SECONDS_PER_HOUR, Store

pytestmark = pytest.mark.anyio


def wake(client: TestClient, task_id: str) -> list[str]:
    message: str = client.get(f"/api/agent/tasks/{task_id}").json()["wake"]
    return message.splitlines()


async def test_wake_carries_what_get_human_task_returns(
    client: TestClient, store: Store, agent: Agent
) -> None:
    fields = [{"name": "loads", "label": "Does it load?", "kind": "yes_no"}]
    task_id = await agent.request(fields=fields)
    store.complete(task_id, "Loads fast", answers={"loads": True})

    headline, task = wake(client, task_id)

    assert headline == f"Human task {task_id} is now done:"
    assert json.loads(task) == await agent("get_human_task", task_id=task_id)
    assert json.loads(task)["answers"] == {"loads": True}


async def test_wake_says_what_to_do_after_a_decline(
    client: TestClient, store: Store, agent: Agent
) -> None:
    task_id = await agent.request()
    store.decline(task_id, "cannot", "")

    assert wake(client, task_id)[-1] == DECLINED["cannot"]


async def test_wake_hands_over_the_humans_question(
    client: TestClient, store: Store, agent: Agent
) -> None:
    task_id = await agent.request()
    store.ask(task_id, "Which region?")

    headline, task, next_step = wake(client, task_id)

    assert "Which region?" in task
    assert "reply_to_human" in next_step
    assert "The agent has your question and will answer" in client.get("/").text


async def test_wake_lists_every_task_in_a_group(
    client: TestClient, store: Store, agent: Agent, clock: Clock
) -> None:
    group_id, tasks = await file_reviews(agent)
    clock.now += 1
    for task_id in tasks:
        store.complete(task_id, "Approved")

    _, group = wake(client, group_id)

    assert [task["result_text"] for task in json.loads(group)["tasks"]] == ["Approved"] * 3


async def test_wake_points_to_attached_files(
    client: TestClient, store: Store, agent: Agent
) -> None:
    task_id = await agent.request()
    client.post(
        f"/tasks/{task_id}",
        data={"action": "done", "text": "See graph"},
        files=[SCREENSHOT],
    )

    _, task, files = wake(client, task_id)

    assert json.loads(task)["files"][0].endswith("graph.png")
    assert "get_human_task" in files


async def test_no_wake_for_a_task_the_agent_cancelled(client: TestClient, agent: Agent) -> None:
    task_id = await agent.request()
    await agent("cancel_human_task", task_id=task_id)

    assert client.get(f"/api/agent/tasks/{task_id}").json()["wake"] is None


async def test_wake_for_a_task_that_expired(client: TestClient, agent: Agent, clock: Clock) -> None:
    task_id = await agent.request(ttl_hours=1)
    clock.now += SECONDS_PER_HOUR

    assert wake(client, task_id)[0] == f"Human task {task_id} is now expired:"
