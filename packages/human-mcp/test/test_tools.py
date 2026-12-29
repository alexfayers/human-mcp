import os
import re
import sqlite3
import threading
from contextlib import closing, suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import jsonschema  # type: ignore[import-untyped]
import pytest
from conftest import INBOX_URL, TASK, Agent, Clock, connect, notified
from mcp.types import TextContent
from sqlalchemy import event
from test_groups import file_reviews

from human_mcp.cli import command_notifier, notify_all, webhook_notifier
from human_mcp.config import Config
from human_mcp.models import MAX_TTL_HOURS, Alert, Capability, DeclineKind, TaskRequest
from human_mcp.report import DECLINED, NEXT_STEP
from human_mcp.store.owners import ABANDONED_SECONDS, ORPHANED_SECONDS, NoTask
from human_mcp.store.store import Store
from human_mcp.tools import HumanTools, create_server
from human_mcp.version import VERSION

pytestmark = pytest.mark.anyio


def task_request(**options: Any) -> TaskRequest:
    defaults: dict[str, Any] = {
        "why": None,
        "urgency": "blocking",
        "agent": None,
        "cwd": None,
        "fields": [],
    }
    return TaskRequest.model_validate(TASK | defaults | options)


async def test_new_human_has_no_capabilities(agent: Agent) -> None:
    capabilities = await agent("list_human_capabilities")
    assert (capabilities["can"], capabilities["cannot"]) == ([], [])


async def test_listed_result_schemas_accept_fields_added_later(agent: Agent) -> None:
    task_id = await agent.request()
    listed = {tool.name: tool.output_schema for tool in (await agent.client.list_tools()).tools}

    for name, arguments in [
        ("list_human_capabilities", {}),
        ("get_human_task", {"task_id": task_id}),
    ]:
        result = await agent(name, **arguments)
        schema = listed[name]
        assert schema is not None
        jsonschema.validate(result | {"added_later": 1}, schema)


async def test_list_shows_open_tasks_filed_from_the_same_directory(
    store: Store, agent: Agent
) -> None:
    asked = await agent.request(cwd="~/git/shop")
    await agent.request(cwd="~/git/shop", title="Already done")
    await agent.request(cwd="~/git/other")
    await agent.request(title="Filed without a directory")
    group = await agent.request(
        cwd="~/git/shop", title="Review 2 PRs", items=[{"title": "PR 1"}, {"title": "PR 2"}]
    )
    store.complete(next(task.id for task in store.inbox() if task.title == "Already done"), "ok")
    store.ask(next(task.id for task in store.inbox() if task.title == "PR 2"), "Which PR?")

    capabilities = await agent("list_human_capabilities", cwd="~/git/shop")

    assert capabilities["pending"] == [
        {"id": asked, "title": TASK["title"], "status": "pending", "orphaned": False},
        {"id": group, "title": "Review 2 PRs", "status": "needs_info", "orphaned": False},
    ]
    [unscoped] = (await agent("list_human_capabilities"))["pending"]
    assert unscoped["title"] == "Filed without a directory"


async def test_list_shows_a_session_only_its_own_open_tasks(agent: Agent) -> None:
    mine = await agent.request(cwd="~/git/shop", session="session-a")
    theirs = await agent.request(cwd="~/git/shop", session="session-b")

    def pending(capabilities: dict[str, Any]) -> list[str]:
        return [task["id"] for task in capabilities["pending"]]

    own = await agent("list_human_capabilities", cwd="~/git/shop", session="session-a")
    everyone = await agent("list_human_capabilities", cwd="~/git/shop")
    assert pending(own) == [mine]
    assert pending(everyone) == [mine, theirs]


TASK_TOOLS = [
    ("get_human_task", {}),
    ("wait_for_human", {}),
    ("reply_to_human", {"text": "PR 1"}),
    ("revise_human_task", {"text": "PR 1"}),
    ("cancel_human_task", {}),
]


@pytest.mark.parametrize(("tool", "arguments"), TASK_TOOLS)
async def test_session_cannot_use_another_sessions_task(
    store: Store, agent: Agent, tool: str, arguments: dict[str, str]
) -> None:
    task_id = await agent.request(session="session-a")
    store.ask(task_id, "Which PR?")

    error = await agent.refused(tool, task_id=task_id, session="session-b", **arguments)

    assert f"No task {task_id!r}" in error
    [task] = store.inbox()
    assert (task.status, len(task.messages)) == ("needs_info", 1)
    await agent(tool, task_id=task_id, session="session-a", **arguments)


async def test_session_cannot_read_another_sessions_group(agent: Agent) -> None:
    group = await agent.request(session="session-a", items=[{"title": "PR 1"}, {"title": "PR 2"}])

    assert f"No task {group!r}" in await agent.refused(
        "get_human_task", task_id=group, session="session-b"
    )


async def test_session_cannot_follow_another_sessions_task(agent: Agent) -> None:
    theirs = await agent.request(session="session-a")

    token = (await agent("list_human_capabilities", session="session-b"))["token"]

    error = await agent.refused(
        "request_human", **TASK, token=token, after=theirs, session="session-b"
    )

    assert f"No task {theirs!r}" in error


async def test_store_refuses_to_change_another_sessions_task(store: Store, agent: Agent) -> None:
    task_id = await agent.request(session="session-a")
    store.ask(task_id, "Which PR?")

    assert not store.reply(task_id, "PR 1", owner="session-b")
    assert not store.cancel(task_id, owner="session-b")
    [task] = store.inbox()
    assert (task.status, len(task.messages)) == ("needs_info", 1)
    assert store.task(task_id, owner="session-b") is None
    with pytest.raises(NoTask):
        store.request(task_request(after=task_id, session="session-b"), ttl_hours=1)
    assert len(store.inbox()) == 1


@pytest.mark.parametrize("items", [None, [{"title": "PR 1"}, {"title": "PR 2"}]])
async def test_request_holds_the_write_lock_while_it_checks_the_earlier_task(
    tmp_path: Path, store: Store, agent: Agent, monkeypatch: pytest.MonkeyPatch, items: Any
) -> None:
    def follows(session: Any, request: TaskRequest) -> None:
        with (
            closing(sqlite3.connect(tmp_path / "human.db", timeout=0)) as other,
            pytest.raises(sqlite3.OperationalError, match="locked"),
        ):
            other.execute("BEGIN IMMEDIATE")
        checked.append(request.after)

    checked: list[str | None] = []
    first = await agent.request(session="session-a")
    monkeypatch.setattr("human_mcp.store.store.follows", follows)

    await agent.request(after=first, session="session-a", items=items)

    assert checked == [first]


async def test_reading_a_task_another_session_just_took_leaves_it_unread(
    tmp_path: Path, store: Store, agent: Agent, monkeypatch: pytest.MonkeyPatch
) -> None:
    def task_then_taken(task_id: str, owner: str | None = None) -> Any:
        task = load(task_id, owner)
        with closing(sqlite3.connect(tmp_path / "human.db")) as other, other:
            other.execute("UPDATE tasks SET session = 'session-b'")
        return task

    task_id = await agent.request(session="session-a")
    store.complete(task_id, "Done")
    load = store.task
    monkeypatch.setattr(store, "task", task_then_taken)

    await agent("get_human_task", task_id=task_id, session="session-a")

    assert store.unread(task_id)


async def test_wait_stops_once_another_session_takes_the_task(tmp_path: Path, clock: Clock) -> None:
    async def taken_over(_: float) -> None:
        clock.now += ABANDONED_SECONDS + 1
        store.claim_orphans("~/git/shop", "session-b", None)

    store = Store(tmp_path, human="ada", clock=clock, sleep=taken_over)
    task_id = store.request(task_request(cwd="~/git/shop", session="session-a"), ttl_hours=48)
    store.seen("session-a")

    assert await store.wait_until_needs_agent(task_id, 60 * 60, owner="session-a") is None
    assert await store.wait_until_needs_agent(task_id, 0, owner="session-a") is None


@pytest.mark.parametrize(("tool", "arguments"), TASK_TOOLS)
async def test_task_tools_work_when_either_side_has_no_session(
    store: Store, agent: Agent, tool: str, arguments: dict[str, str]
) -> None:
    unbound = await agent.request()
    bound = await agent.request(session="session-a", ttl_hours=48)
    for task_id in (unbound, bound):
        store.ask(task_id, "Which PR?")

    await agent(tool, task_id=unbound, session="session-b", **arguments)
    await agent(tool, task_id=bound, **arguments)


async def test_new_session_takes_over_an_orphaned_task(
    store: Store, agent: Agent, clock: Clock
) -> None:
    task_id = await agent.request(cwd="~/git/shop", session="old", ttl_hours=48)
    clock.now += ABANDONED_SECONDS + 1

    capabilities = await agent(
        "list_human_capabilities", cwd="~/git/shop", session="new", session_label="fix-ci"
    )

    assert capabilities["pending"] == [
        {"id": task_id, "title": TASK["title"], "status": "pending", "orphaned": True}
    ]
    [task] = store.inbox()
    assert (task.session, task.session_label) == ("new", "fix-ci")


async def test_with_the_default_ttl_a_task_is_taken_over_only_after_its_session_is_gone(
    store: Store, agent: Agent, clock: Clock
) -> None:
    task_id = await agent.request(cwd="~/git/shop", session="old")
    clock.now += ABANDONED_SECONDS - 1
    before = await agent("list_human_capabilities", cwd="~/git/shop", session="new")
    clock.now += 2

    after = await agent("list_human_capabilities", cwd="~/git/shop", session="new")

    assert before["pending"] == []
    assert [task["id"] for task in after["pending"]] == [task_id]


async def test_a_task_just_taken_over_stays_with_its_new_session(
    store: Store, agent: Agent, clock: Clock
) -> None:
    await agent.request(cwd="~/git/shop", session="old", ttl_hours=48)
    clock.now += ABANDONED_SECONDS + 1
    await agent("list_human_capabilities", cwd="~/git/shop", session="new")

    capabilities = await agent("list_human_capabilities", cwd="~/git/shop", session="newer")

    assert capabilities["pending"] == []
    assert {task.session for task in store.inbox()} == {"new"}


async def test_new_session_takes_over_a_question_its_owner_read_and_left(
    store: Store, agent: Agent, clock: Clock
) -> None:
    task_id = await agent.request(cwd="~/git/shop", session="old", ttl_hours=48)
    store.ask(task_id, "Which PR?")
    await agent("get_human_task", task_id=task_id, session="old")
    clock.now += ABANDONED_SECONDS + 1

    capabilities = await agent("list_human_capabilities", cwd="~/git/shop", session="new")

    assert [task["id"] for task in capabilities["pending"]] == [task_id]
    await agent("reply_to_human", task_id=task_id, text="PR 1", session="new")


async def test_new_session_leaves_a_question_its_owner_is_working_on(
    store: Store, agent: Agent, clock: Clock
) -> None:
    task_id = await agent.request(cwd="~/git/shop", session="old", ttl_hours=48)
    store.ask(task_id, "Which PR?")
    clock.now += ABANDONED_SECONDS
    await agent("list_human_capabilities", cwd="~/git/other", session="old")
    clock.now += 1

    capabilities = await agent("list_human_capabilities", cwd="~/git/shop", session="new")

    assert capabilities["pending"] == []
    assert {task.session for task in store.inbox()} == {"old"}


async def test_new_session_leaves_tasks_of_a_session_busy_elsewhere(
    store: Store, agent: Agent, clock: Clock
) -> None:
    await agent.request(cwd="~/git/shop", session="old", ttl_hours=48)
    clock.now += ABANDONED_SECONDS - 1

    capabilities = await agent("list_human_capabilities", cwd="~/git/shop", session="new")

    assert capabilities["pending"] == []
    assert {task.session for task in store.inbox()} == {"old"}


async def test_new_session_takes_over_a_task_with_no_session(
    store: Store, agent: Agent, clock: Clock
) -> None:
    task_id = await agent.request(cwd="~/git/shop")
    clock.now += ORPHANED_SECONDS + 1

    capabilities = await agent("list_human_capabilities", cwd="~/git/shop", session="new")

    assert [task["id"] for task in capabilities["pending"]] == [task_id]


async def test_new_session_leaves_a_task_of_a_session_never_seen(
    store: Store, agent: Agent, clock: Clock
) -> None:
    store.request(task_request(cwd="~/git/shop", session="ghost"), ttl_hours=48)
    clock.now += ABANDONED_SECONDS + 1

    capabilities = await agent("list_human_capabilities", cwd="~/git/shop", session="new")

    assert capabilities["pending"] == []


async def test_new_session_takes_over_while_a_task_with_no_session_is_watched(
    agent: Agent, clock: Clock
) -> None:
    task_id = await agent.request(cwd="~/git/shop", session="old", ttl_hours=48)
    watched = await agent.request(cwd="~/git/other", ttl_hours=48)
    clock.now += ABANDONED_SECONDS + 1
    await agent("wait_for_human", task_id=watched)

    capabilities = await agent("list_human_capabilities", cwd="~/git/shop", session="new")

    assert [task["id"] for task in capabilities["pending"]] == [task_id]


async def test_new_session_leaves_a_watched_task_alone(agent: Agent, clock: Clock) -> None:
    task_id = await agent.request(cwd="~/git/shop", session="old", ttl_hours=48)
    clock.now += ABANDONED_SECONDS
    await agent("wait_for_human", task_id=task_id)

    capabilities = await agent("list_human_capabilities", cwd="~/git/shop", session="new")

    assert capabilities["pending"] == []


async def test_new_session_leaves_tasks_of_a_session_still_waiting_on_another(
    store: Store, agent: Agent, clock: Clock
) -> None:
    await agent.request(cwd="~/git/shop", session="old", ttl_hours=48)
    watched = await agent.request(cwd="~/git/other", session="old", title="Watched", ttl_hours=48)
    clock.now += ABANDONED_SECONDS + 1
    await agent("wait_for_human", task_id=watched, session="old")

    capabilities = await agent("list_human_capabilities", cwd="~/git/shop", session="new")

    assert capabilities["pending"] == []
    assert {task.session for task in store.inbox()} == {"old"}


async def test_new_session_takes_orphans_only_from_its_own_cwd(agent: Agent, clock: Clock) -> None:
    await agent.request(cwd="~/git/other", session="old", ttl_hours=48)
    clock.now += ABANDONED_SECONDS + 1

    capabilities = await agent("list_human_capabilities", cwd="~/git/shop", session="new")

    assert capabilities["pending"] == []


async def test_new_session_takes_the_whole_orphaned_group(
    store: Store, agent: Agent, clock: Clock
) -> None:
    group = await agent.request(
        cwd="~/git/shop", session="old", items=[{"title": "PR 1"}, {"title": "PR 2"}], ttl_hours=48
    )
    clock.now += ABANDONED_SECONDS + 1
    store.ask(next(task.id for task in store.inbox() if task.title == "PR 2"), "Which PR?")
    await agent("get_human_task", task_id=group)

    capabilities = await agent("list_human_capabilities", cwd="~/git/shop", session="new")

    assert [task["id"] for task in capabilities["pending"]] == [group]
    assert {task.session for task in store.inbox()} == {"new"}


async def test_request_does_not_take_orphaned_tasks(
    store: Store, agent: Agent, clock: Clock
) -> None:
    await agent.request(cwd="~/git/shop", session="old", ttl_hours=48)
    clock.now += ABANDONED_SECONDS + 1

    await agent.request(cwd="~/git/shop", session="new", title="Another task", ttl_hours=48)

    assert {task.title: task.session for task in store.inbox()} == {
        TASK["title"]: "old",
        "Another task": "new",
    }


@pytest.mark.parametrize("capability", ["touch-key", "Touch  KEY"])
async def test_request_the_human_cannot_do_is_rejected_with_the_list(
    store: Store, agent: Agent, capability: str
) -> None:
    store.save_capability("Read dashboards", can=True)
    store.save_capability("Touch key", can=False)

    token = await agent.token()
    error = await agent.refused(
        "request_human", **TASK | {"capability": capability, "token": token}
    )

    assert "cannot" in error and "read-dashboards" in error


async def test_token_holds_while_only_what_the_human_can_do_changes(
    store: Store, agent: Agent
) -> None:
    token = await agent.token()
    store.save_capability("Review PRs in example/shop", can=True)

    assert await agent("request_human", **TASK | {"token": token})


async def test_agent_confirms_it_did_a_task_the_human_sent_back(store: Store, agent: Agent) -> None:
    token = await agent.token()
    task_id = await agent.request()
    store.decline(task_id, "agent_can", "Check the logs")
    assert (await agent("list_human_capabilities"))["agent_can"] == []

    await agent("confirm_human_agent_can", task_id=task_id)

    capabilities = await agent("list_human_capabilities")
    assert [each["summary"] for each in capabilities["agent_can"]] == ["Read dashboards for shop"]
    assert (capabilities["can"], capabilities["cannot"]) == ([], [])
    assert capabilities["token"] != token
    error = await agent.refused(
        "request_human",
        **TASK | {"capability": "read-dashboards-for-shop", "token": capabilities["token"]},
    )
    assert "yourself" in error


async def test_agent_cannot_confirm_a_task_the_human_did_not_send_back(
    store: Store, agent: Agent
) -> None:
    done, skipped = [await agent.request() for _ in range(2)]
    store.decline(skipped, "not_now", "")

    for task_id in (done, skipped, "unknown"):
        assert await agent.refused("confirm_human_agent_can", task_id=task_id)
    assert (await agent("list_human_capabilities"))["agent_can"] == []


async def test_session_cannot_confirm_another_sessions_task(store: Store, agent: Agent) -> None:
    task_id = await agent.request(session="session-a")
    store.decline(task_id, "agent_can", "Check the logs")

    error = await agent.refused("confirm_human_agent_can", task_id=task_id, session="session-b")

    assert f"No task {task_id!r}" in error
    assert (await agent("list_human_capabilities"))["agent_can"] == []
    await agent("confirm_human_agent_can", task_id=task_id, session="session-a")


async def test_a_new_human_name_keeps_the_data_saved_under_the_old_one(
    store: Store, agent: Agent, tmp_path: Path, clock: Clock
) -> None:
    store.save_capability("Check the logs", can=True)
    task_id = await agent.request()

    renamed = Store(tmp_path, human="bob", clock=clock).capabilities()

    assert [each.summary for each in renamed.can] == ["Check the logs"]
    assert [each.id for each in renamed.pending] == [task_id]


@pytest.mark.parametrize("token", [None, "stale"])
async def test_request_needs_the_token_of_the_current_list(
    store: Store, agent: Agent, token: str | None
) -> None:
    token = token and await agent.token()
    store.save_capability("Approve deploys", can=False)

    error = await agent.refused("request_human", **TASK | {"token": token})

    assert "Approve deploys" in error
    [fresh] = re.findall(r'"token":"([^"]+)"', error)
    assert fresh == await agent.token() != token
    assert await agent("request_human", **TASK | {"token": fresh})


async def test_request_named_like_a_saved_capability_reuses_it(store: Store, agent: Agent) -> None:
    store.save_capability("Review PRs in example/shop", can=True)

    await agent.request(capability="review prs in  Example/Shop")

    [task] = store.inbox()
    assert task.capability == "Review PRs in example/shop"


@pytest.mark.parametrize(
    ("part", "text"),
    [
        ("title", "x" * 81),
        ("steps", "x" * 301),
        ("steps", "1. a\n2. b\n3. c\n4. d"),
        ("steps", "```\n" + "x" * 8001 + "\n```"),
        ("why", "x" * 161),
        ("needed", "x" * 161),
    ],
)
async def test_wordy_request_is_rejected_with_what_to_shorten(
    agent: Agent, part: str, text: str
) -> None:
    error = await agent.refused(
        "request_human", **TASK | {part: text, "token": await agent.token()}
    )

    assert re.search(f"^{part}$", error, re.MULTILINE)


async def test_agents_see_the_limits_in_the_tool_schema(agent: Agent) -> None:
    [tool] = [
        tool for tool in (await agent.client.list_tools()).tools if tool.name == "request_human"
    ]
    properties = tool.input_schema["properties"]

    assert properties["title"]["maxLength"] == 80
    assert "3 steps" in properties["steps"]["description"]


async def test_capability_name_without_a_letter_or_digit_is_rejected(agent: Agent) -> None:
    error = await agent.refused(
        "request_human", **TASK | {"capability": "?!", "token": await agent.token()}
    )
    assert "capability" in error


async def test_new_capability_named_with_a_slug_is_rejected(agent: Agent) -> None:
    error = await agent.refused(
        "request_human", **TASK | {"capability": "refresh-login", "token": await agent.token()}
    )
    assert "plain words" in error


async def test_new_capability_in_plain_words_is_accepted(store: Store, agent: Agent) -> None:
    await agent.request(capability="Refresh the sign-in")

    [task] = store.inbox()
    assert task.capability == "Refresh the sign-in"


@pytest.mark.parametrize(
    "form",
    [
        {"fields": [{"name": "ok", "label": "OK?", "kind": "yes_no"}] * 2},
        {
            "fields": [
                {"name": "region", "label": "Region", "kind": "text", "options": ["eu", "us"]}
            ]
        },
        {"fields": [{"name": "region", "label": "Region", "kind": "choice"}]},
    ],
)
async def test_unclear_form_is_rejected(agent: Agent, form: dict[str, Any]) -> None:
    token = await agent.token()
    assert "fields" in await agent.refused("request_human", **TASK | form | {"token": token})


@pytest.mark.parametrize("ttl_hours", [0, -1, MAX_TTL_HOURS + 1])
async def test_ttl_outside_the_allowed_range_is_rejected(agent: Agent, ttl_hours: float) -> None:
    error = await agent.refused(
        "request_human", **TASK | {"ttl_hours": ttl_hours, "token": await agent.token()}
    )
    assert "ttl_hours" in error


async def test_commands_do_not_count_towards_the_step_limit(agent: Agent) -> None:
    steps = "Run:\n```\n" + "x" * 400 + "\n```"

    assert (await agent("get_human_task", task_id=await agent.request(steps=steps)))["status"] == (
        "pending"
    )


async def test_a_long_script_fits_in_task_and_item_steps(agent: Agent) -> None:
    steps = "Run:\n```\n" + "x" * 6000 + "\n```"

    await agent.request(steps=steps)
    await agent.request(items=[{"title": name, "steps": steps} for name in ("One", "Two")])


async def test_text_inside_a_longer_fence_does_not_count_towards_the_step_limit(
    agent: Agent,
) -> None:
    steps = "Post:\n````\n```\n" + "x" * 400 + "\n```\n- one\n- two\n- three\n- four\n````"

    assert (await agent("get_human_task", task_id=await agent.request(steps=steps)))["status"] == (
        "pending"
    )


async def test_agent_can_cancel_a_pending_task(store: Store, agent: Agent) -> None:
    store.save_capability("Read dashboards", can=True)
    task_id = await agent.request(capability="read-dashboards")

    assert (await agent("get_human_task", task_id=task_id))["status"] == "pending"
    assert (await agent("cancel_human_task", task_id=task_id))["status"] == "cancelled"


async def test_a_cancelled_task_is_never_seen_unread(
    store: Store, agent: Agent, tmp_path: Path
) -> None:
    task_id = await agent.request()
    seen: list[tuple[str, bool]] = []

    def look(_: object) -> None:
        with closing(sqlite3.connect(tmp_path / "human.db")) as database:
            seen.extend(
                database.execute(
                    "SELECT status, agent_read_at IS NULL OR agent_read_at < updated_at FROM tasks"
                )
            )

    event.listen(store._sessions, "after_commit", look)
    store.cancel(task_id)

    assert ("cancelled", True) not in seen


@pytest.mark.parametrize("kind", ["cannot", "not_now", "agent_can"])
async def test_declined_task_tells_the_agent_not_to_ask_again(
    store: Store, agent: Agent, kind: DeclineKind
) -> None:
    task_id = await agent.request()
    store.decline(task_id, kind, "")

    content = (await agent.call("get_human_task", task_id=task_id)).content
    texts = [block.text for block in content if isinstance(block, TextContent)]

    assert texts[-1] == DECLINED[kind]


async def test_reply_to_an_unknown_task_says_it_does_not_exist(agent: Agent) -> None:
    assert "No task" in await agent.refused("reply_to_human", task_id="unknown", text="Ireland")


async def test_wait_returns_at_once_when_the_task_is_finished(agent: Agent, clock: Clock) -> None:
    task_id = await agent.request()
    await agent("cancel_human_task", task_id=task_id)

    assert (await agent("wait_for_human", task_id=task_id))["status"] == "cancelled"
    assert clock.now == 0


async def test_wait_ends_with_the_next_step_when_the_human_asks(store: Store, agent: Agent) -> None:
    task_id = await agent.request()
    store.ask(task_id, "Which region?")

    result = await agent.call("wait_for_human", task_id=task_id)

    assert result.content[-1] == TextContent(type="text", text=NEXT_STEP["needs_info"])


async def test_wait_gives_up_while_the_human_is_still_working(agent: Agent, clock: Clock) -> None:
    task_id = await agent.request()
    waited: list[float] = []

    async def report(progress: float, total: float | None, message: str | None) -> None:
        waited.append(progress)

    result = await agent.client.call_tool(
        "wait_for_human", {"task_id": task_id}, progress_callback=report
    )

    assert (result.structured_content or {})["status"] == "pending"
    assert clock.now == 45
    assert waited == [15, 30]


async def test_wait_returns_when_the_task_expires(agent: Agent, clock: Clock) -> None:
    task_id = await agent.request(ttl_hours=0.005)

    assert (await agent("wait_for_human", task_id=task_id))["status"] == "expired"
    assert clock.now == 18


async def test_human_is_notified_with_the_task_link(store: Store) -> None:
    async with notified(store, "notify-send", "Task: {title}", "{url}") as (agent, commands):
        receipt = await agent("request_human", **TASK | {"token": await agent.token()})

    assert receipt["inbox_url"] == f"{INBOX_URL}#{receipt['id']}"
    assert commands == [["notify-send", "Task: Read the error rate", receipt["inbox_url"]]]


async def test_notify_command_is_read_from_the_config_for_each_task(store: Store) -> None:
    configs = iter([Config(), Config(notify_command=["notify-send", "{title}"])])
    commands: list[list[str]] = []
    notify = command_notifier(lambda: next(configs), run=commands.append)

    async with connect(HumanTools(store, Config())) as agent:
        for _ in range(2):
            await agent.request()
            alert = store.take_alert(0)
            assert alert
            notify(alert)

    assert commands == [["notify-send", "Read the error rate"]]


def ok(calls: list[tuple[str, dict[str, Any]]], url: str, kwargs: dict[str, Any]) -> Any:
    calls.append((url, kwargs["json"]))
    return SimpleNamespace(is_error=False, status_code=200)


async def test_webhook_notifier_logs_the_status_but_not_the_url(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    secret = "https://hooks.example.com/secret"
    notify = webhook_notifier(
        lambda: Config.model_validate({"notify_webhook": secret}),
        post=lambda url, **kwargs: SimpleNamespace(is_error=True, status_code=503),
    )

    async with connect(HumanTools(store, Config())) as agent:
        await agent.request()
        alert = store.take_alert(0)
        assert alert
        notify(alert)

    err = capsys.readouterr().err
    assert "503" in err
    assert secret not in err


async def test_webhook_notifier_posts_the_filled_body(store: Store) -> None:
    config = Config.model_validate(
        {
            "notify_webhook": "https://hooks.example.com/x",
            "notify_webhook_body": {"text": "{title}", "extra": {"links": ["{url}"], "n": 1}},
        }
    )
    calls: list[tuple[str, dict[str, Any]]] = []
    notify = webhook_notifier(lambda: config, post=lambda url, **kwargs: ok(calls, url, kwargs))

    async with connect(HumanTools(store, Config())) as agent:
        await agent.request()
        alert = store.take_alert(0)
        assert alert
        notify(alert)

    assert calls == [
        (
            "https://hooks.example.com/x",
            {
                "text": "Read the error rate",
                "extra": {"links": [config.task_url(alert.task_id)], "n": 1},
            },
        )
    ]


async def test_notify_all_runs_the_rest_when_one_notifier_fails(store: Store) -> None:
    done = threading.Event()
    titles: list[str] = []

    def broken(alert: Alert) -> None:
        raise OSError("down")

    def working(alert: Alert) -> None:
        titles.append(alert.title)
        done.set()

    async with connect(HumanTools(store, Config())) as agent:
        await agent.request()
        alert = store.take_alert(0)
        assert alert
        notify_all(broken, working)(alert)

    assert done.wait(5)
    assert titles == ["Read the error rate"]


async def test_receipt_links_to_the_public_url(store: Store) -> None:
    async with connect(
        HumanTools(store, Config.model_validate({"public_url": "https://inbox.example.com"}))
    ) as agent:
        receipt = await agent("request_human", **TASK | {"token": await agent.token()})

    assert receipt["inbox_url"] == f"https://inbox.example.com/#{receipt['id']}"


async def test_tools_restart_the_inbox_if_it_stopped(store: Store) -> None:
    checks: list[None] = []

    async with connect(HumanTools(store, Config(), inbox=lambda: checks.append(None))) as agent:
        task_id = await agent.request()
        await agent("get_human_task", task_id=task_id)

    assert len(checks) == 2


async def test_only_request_human_tells_agents_when_to_hand_work_to_the_human(
    tools: HumanTools,
) -> None:
    server = create_server(tools)
    assert server.instructions
    rule = server.instructions.splitlines()[0]
    starts = {
        tool.name: (tool.description or "").startswith(rule) for tool in await server.list_tools()
    }

    assert "request_human" in rule
    assert {name for name, start in starts.items() if start} == {"request_human"}


def test_agents_answer_a_question_only_through_the_tool(tools: HumanTools) -> None:
    assert "answer only with reply_to_human" in (create_server(tools).instructions or "")


@pytest.mark.parametrize("wakes", [False, True])
def test_agents_wait_unless_an_add_on_wakes_them(tools: HumanTools, wakes: bool) -> None:
    instructions = create_server(tools, wakes=wakes).instructions or ""

    assert ("Then end your turn" in instructions) is wakes
    assert ("Then call wait_for_human" in instructions) is not wakes


OLDER_TASKS = """CREATE TABLE tasks (
    id TEXT PRIMARY KEY, human TEXT NOT NULL, title TEXT NOT NULL, steps TEXT NOT NULL,
    needed TEXT NOT NULL, why TEXT, urgency TEXT NOT NULL, agent TEXT, cwd TEXT,
    status TEXT NOT NULL CHECK (status IN ('pending', 'done')), decline_kind TEXT,
    result_text TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL,
    expires_at REAL NOT NULL, last_waited_at REAL
)"""


async def test_store_upgrades_a_database_from_an_older_version(
    tmp_path: Path, clock: Clock
) -> None:
    older = sqlite3.connect(tmp_path / "human.db")
    older.execute(OLDER_TASKS)
    older.execute(
        "INSERT INTO tasks VALUES ('old', 'ada', 'Kept', '', 'x', NULL, 'blocking',"
        " NULL, NULL, 'done', NULL, 'ok', 0, 0, 9e9, NULL)"
    )
    older.commit()
    store = Store(tmp_path, human="ada", clock=clock, sleep=clock.sleep)

    async with connect(HumanTools(store, Config())) as agent:
        follow_up = await agent.request(after="old")

    kept, released = store.task("old"), store.task(follow_up)
    assert kept and kept.result_text == "ok"
    assert released and released.status == "pending"


async def test_upgrade_lets_a_new_session_take_over_a_task_an_hour_later(
    tmp_path: Path, clock: Clock
) -> None:
    store = Store(tmp_path, human="ada", clock=clock, sleep=clock.sleep)
    async with connect(HumanTools(store, Config())) as agent:
        task_id = await agent.request(cwd="~/git/shop", session="old", ttl_hours=48)
    with closing(sqlite3.connect(tmp_path / "human.db")) as older, older:
        older.execute("DROP TABLE sessions")
    clock.now += 2 * ABANDONED_SECONDS
    upgraded = Store(tmp_path, human="ada", clock=clock, sleep=clock.sleep)

    async with connect(HumanTools(upgraded, Config())) as agent:
        before = await agent("list_human_capabilities", cwd="~/git/shop", session="new")
        clock.now += ABANDONED_SECONDS + 1
        after = await agent("list_human_capabilities", cwd="~/git/shop", session="new")

    assert before["pending"] == []
    assert [task["id"] for task in after["pending"]] == [task_id]


def test_upgrade_does_not_alert_tasks_already_open(tmp_path: Path, clock: Clock) -> None:
    older = sqlite3.connect(tmp_path / "human.db")
    older.execute(OLDER_TASKS)
    older.execute(
        "INSERT INTO tasks VALUES ('old', 'ada', 'Open', '', 'x', NULL, 'blocking',"
        " NULL, NULL, 'pending', NULL, NULL, 0, 0, 9e9, NULL)"
    )
    older.commit()

    assert Store(tmp_path, human="ada", clock=clock).take_alert(0) is None


RAW_SQL_SCHEMA = [
    """CREATE TABLE capabilities (
    id TEXT PRIMARY KEY,
    human TEXT NOT NULL,
    summary TEXT NOT NULL,
    can INTEGER NOT NULL CHECK (can IN (0, 1)),
    created_at REAL NOT NULL
)""",
    """CREATE TABLE task_groups (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    as_answered INTEGER NOT NULL CHECK (as_answered IN (0, 1))
)""",
    """CREATE TABLE tasks (
    id TEXT PRIMARY KEY,
    human TEXT NOT NULL,
    title TEXT NOT NULL,
    steps TEXT NOT NULL,
    needed TEXT NOT NULL,
    why TEXT,
    urgency TEXT NOT NULL CHECK (urgency IN ('blocking', 'whenever')),
    agent TEXT,
    cwd TEXT,
    session TEXT,
    session_label TEXT,
    status TEXT NOT NULL CHECK (status IN ('waiting', 'pending', 'needs_info', 'done', 'failed',
        'declined', 'cancelled', 'expired')),
    decline_kind TEXT CHECK (decline_kind IN ('cannot', 'too_much_effort')),
    result_text TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    last_waited_at REAL,
    agent_read_at REAL,
    fields TEXT NOT NULL DEFAULT '[]',
    answers TEXT,
    group_id TEXT REFERENCES task_groups (id),
    capability TEXT NOT NULL DEFAULT '',
    after TEXT
)""",
    """CREATE TABLE messages (
    id INTEGER PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks (id),
    author TEXT NOT NULL CHECK (author IN ('human', 'agent')),
    text TEXT NOT NULL,
    created_at REAL NOT NULL
)""",
]


async def test_store_keeps_the_data_of_a_database_built_with_raw_sql(
    tmp_path: Path, clock: Clock
) -> None:
    older = sqlite3.connect(tmp_path / "human.db")
    for table in RAW_SQL_SCHEMA:
        older.execute(table)
    older.execute("INSERT INTO capabilities VALUES ('read-logs', 'ada', 'Read logs', 1, 0)")
    older.execute("INSERT INTO task_groups VALUES ('reviews', 'Review PRs', 1)")
    fields = '[{"name":"ok","label":"Looks fine?","optional":false,"kind":"yes_no"}]'
    for task_id, group_id, status, answers in [
        ("second", "reviews", "pending", None),
        ("first", "reviews", "done", '{"ok": true}'),
        ("asked", None, "needs_info", None),
    ]:
        older.execute(
            "INSERT INTO tasks VALUES (?, 'ada', ?, '', 'x', NULL, 'blocking', NULL, '~/shop',"
            " NULL, NULL, ?, NULL, NULL, 0, 0, 9e9, NULL, NULL, ?, ?, ?, 'Read logs', NULL)",
            (task_id, task_id.title(), status, fields, answers, group_id),
        )
    older.execute("INSERT INTO messages VALUES (1, 'asked', 'human', 'Which host?', 0)")
    older.commit()
    store = Store(tmp_path, human="ada", clock=clock, sleep=clock.sleep)

    group, asked = store.task("reviews"), store.task("asked")
    assert store.capabilities().can == [Capability(id="read-logs", summary="Read logs")]
    assert group and [(task.id, task.answers) for task in group.tasks] == [
        ("second", None),
        ("first", {"ok": True}),
    ]
    assert asked and [message.text for message in asked.messages] == ["Which host?"]
    assert [field.name for field in store.form("asked")[0]] == ["ok"]
    assert [pending.id for pending in store.capabilities(cwd="~/shop").pending] == [
        "reviews",
        "asked",
    ]


async def test_store_renames_outcomes_an_older_version_wrote(tmp_path: Path, clock: Clock) -> None:
    older = sqlite3.connect(tmp_path / "human.db")
    for table in RAW_SQL_SCHEMA:
        older.execute(table)
    for task_id, status, decline_kind in [
        ("failed", "failed", None),
        ("effort", "declined", "too_much_effort"),
        ("cannot", "declined", "cannot"),
    ]:
        older.execute(
            "INSERT INTO tasks VALUES (?, 'ada', 'Old', '', 'x', NULL, 'blocking', NULL, NULL,"
            " NULL, NULL, ?, ?, NULL, 0, 0, 9e9, NULL, NULL, '[]', NULL, NULL, '', NULL)",
            (task_id, status, decline_kind),
        )
    older.commit()
    store = Store(tmp_path, human="ada", clock=clock, sleep=clock.sleep)

    outcomes = [store.task(task_id) for task_id in ("failed", "effort", "cannot")]
    assert [(task.status, task.decline_kind) for task in outcomes if task] == [
        ("declined", "cannot"),
        ("declined", "not_now"),
        ("declined", "cannot"),
    ]


def test_server_reports_the_package_version(tools: HumanTools) -> None:
    assert create_server(tools)._lowlevel_server.version == VERSION


async def test_wait_tells_the_progress_callback_how_long_it_has_waited(
    store: Store, agent: Agent, clock: Clock
) -> None:
    task_id = await agent.request()
    clock.now = 1000
    waited: list[float] = []

    async def report(seconds: float) -> None:
        waited.append(seconds)

    task = await store.wait_until_needs_agent(task_id, 40, report)

    assert task and task.status == "pending"
    assert waited == [15, 30]
    assert clock.now == 1040


async def test_wait_without_a_progress_callback_still_waits(
    store: Store, agent: Agent, clock: Clock
) -> None:
    task_id = await agent.request()

    task = await store.wait_until_needs_agent(task_id, 20)

    assert task and task.status == "pending"
    assert clock.now == 20


async def test_wait_marks_the_task_as_watched_from_when_it_starts(
    store: Store, agent: Agent, clock: Clock
) -> None:
    task_id = await agent.request()
    clock.now += ORPHANED_SECONDS + 1
    [abandoned] = store.inbox()

    await store.wait_until_needs_agent(task_id, 1)

    [watched] = store.inbox()
    assert not abandoned.agent_waiting and watched.agent_waiting


async def test_a_long_wait_keeps_marking_the_task_as_watched(
    store: Store, agent: Agent, clock: Clock
) -> None:
    task_id = await agent.request()

    await store.wait_until_needs_agent(task_id, ORPHANED_SECONDS + 100)
    clock.now += ORPHANED_SECONDS - 20

    [task] = store.inbox()
    assert task.agent_waiting


async def test_request_defaults_to_a_blocking_task_that_is_not_watching_a_pr(
    store: Store, agent: Agent
) -> None:
    await agent.request()

    [task] = store.inbox()

    assert task.urgency == "blocking"
    assert task.pr is None and task.pr_done_when is None


async def test_request_with_a_pr_is_done_once_it_is_reviewed_by_default(
    store: Store, agent: Agent
) -> None:
    task_id = await agent.request(pr="https://github.com/example/shop/pull/1")

    [watched] = store.watched_prs()

    assert (watched.task_id, watched.done_when) == (task_id, "reviewed")


async def test_request_for_a_group_answers_it_all_at_once_by_default(
    store: Store, agent: Agent, clock: Clock
) -> None:
    group_id, (first, _, _) = await file_reviews(agent)
    clock.now += 1

    store.complete(first, "Approved")

    assert not (await agent("get_human_task", task_id=group_id))["needs_agent"]


def test_notify_command_gets_agent_text_that_cannot_act_as_a_flag_or_control_code() -> None:
    commands: list[list[str]] = []
    notify = command_notifier(
        lambda: Config(notify_command=["notify-send", "{title}", "{url}"]), run=commands.append
    )
    notify(Alert(title="--urgency=critical\x1b[2J\nhi", task_id="t1"))
    title = commands[0][1]
    assert not title.startswith("-")
    assert "\x1b" not in title
    assert "\n" not in title
    assert "hi" in title


@pytest.mark.parametrize(
    ("name", "problem"),
    [
        ("pipe", "not a file"),
        ("binary.bin", "not a UTF-8 text file"),
        ("relative.sh", "absolute path"),
    ],
)
async def test_a_script_file_that_cannot_be_shown_is_refused(
    store: Store, tmp_path: Path, name: str, problem: str
) -> None:
    os.mkfifo(tmp_path / "pipe")

    def release_a_blocked_reader() -> None:
        with suppress(OSError):  # Fails at once when nothing reads the pipe.
            os.close(os.open(tmp_path / "pipe", os.O_WRONLY | os.O_NONBLOCK))

    timeout = threading.Timer(5, release_a_blocked_reader)
    timeout.start()
    (tmp_path / "binary.bin").write_bytes(b"\x00\x01")
    path = name if name == "relative.sh" else str(tmp_path / name)

    async with connect(HumanTools(store, Config(), reads_files=True)) as agent:
        error = await agent.refused(
            "request_human", **TASK, token=await agent.token(), script_file=path
        )
    timeout.cancel()

    assert problem in error


async def test_a_remote_server_reads_no_script_file(agent: Agent, tmp_path: Path) -> None:
    script = tmp_path / "script.sh"
    script.write_text("echo secret")

    error = await agent.refused(
        "request_human", **TASK, token=await agent.token(), script_file=str(script)
    )

    assert "local human-mcp server" in error
