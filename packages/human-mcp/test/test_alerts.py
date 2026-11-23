import time
from pathlib import Path

import anyio
import pytest
from conftest import Agent, Clock, connect
from starlette.testclient import TestClient

from human_mcp.config import Config
from human_mcp.inbox.app import create_app
from human_mcp.models import Alert
from human_mcp.store import Store
from human_mcp.tools import HumanTools

pytestmark = pytest.mark.anyio

WINDOW = 60


async def test_tasks_filed_close_together_share_one_alert(
    agent: Agent, store: Store, clock: Clock
) -> None:
    first = await agent.request(title="Read the error rate")
    assert store.take_alert(WINDOW) == Alert(title="Read the error rate", task_id=first)

    second = await agent.request(title="Check the logs", session="one")
    await agent.request(title="Log in", session="two")
    await agent.request(title="Restart the job", session="two")
    clock.now += WINDOW - 1
    assert store.take_alert(WINDOW) is None

    clock.now += 1
    assert store.take_alert(WINDOW) == Alert(title="Check the logs and 2 more", task_id=second)


async def test_a_task_is_alerted_only_once(agent: Agent, store: Store) -> None:
    await agent.request()

    assert store.take_alert(0)
    assert store.take_alert(0) is None


async def test_no_batch_window_alerts_every_pass(agent: Agent, store: Store) -> None:
    first = await agent.request(title="Read the error rate")
    assert store.take_alert(0) == Alert(title="Read the error rate", task_id=first)

    second = await agent.request(title="Check the logs")
    assert store.take_alert(0) == Alert(title="Check the logs", task_id=second)


async def test_a_task_closed_before_its_alert_is_not_announced(
    agent: Agent, store: Store, clock: Clock
) -> None:
    await agent.request()
    store.take_alert(WINDOW)
    cancelled = await agent.request(title="Check the logs")
    kept = await agent.request(title="Log in")
    await agent("cancel_human_task", task_id=cancelled)

    clock.now += WINDOW
    assert store.take_alert(WINDOW) == Alert(title="Log in", task_id=kept)


async def test_inbox_daemon_sends_the_alerts(tmp_path: Path) -> None:
    store = Store(tmp_path, human="ada", poll_seconds=0.01)
    async with connect(HumanTools(store, Config())) as agent:
        task_id = await agent.request(title="Read the error rate")
    alerts: list[Alert] = []

    with TestClient(create_app(store, notify=alerts.append)):
        deadline = time.monotonic() + 5
        while not alerts and time.monotonic() < deadline:
            time.sleep(0.01)

    assert alerts == [Alert(title="Read the error rate", task_id=task_id)]


async def test_inbox_daemon_keeps_alerting_after_the_alert_command_fails(tmp_path: Path) -> None:
    store = Store(tmp_path, human="ada", poll_seconds=0.01)
    alerts: list[Alert] = []

    def notify(alert: Alert) -> None:
        alerts.append(alert)
        if len(alerts) == 1:
            raise FileNotFoundError("notify-send")

    async with connect(HumanTools(store, Config())) as agent:
        with TestClient(create_app(store, notify=notify, retry_seconds=0.01)):
            for title in ["Read the error rate", "Check the logs"]:
                task_id = await agent.request(title=title)
                deadline = time.monotonic() + 5
                while alerts[-1:] != [Alert(title=title, task_id=task_id)]:
                    assert time.monotonic() < deadline
                    await anyio.sleep(0.01)
