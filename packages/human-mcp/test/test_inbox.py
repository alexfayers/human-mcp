import itertools
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import PNG, SCREENSHOT, Agent, Clock, connect
from mcp.types import ImageContent
from sqlalchemy import event
from starlette.testclient import TestClient
from starlette.types import Message, Receive, Scope, Send
from test_groups import file_reviews

from human_mcp.config import Config
from human_mcp.inbox.app import create_app, updates
from human_mcp.inbox.headers import SECURITY_HEADERS
from human_mcp.inbox.limits import MAX_FILES, BodyLimit
from human_mcp.store.files import Upload
from human_mcp.store.owners import ORPHANED_SECONDS
from human_mcp.store.store import Store
from human_mcp.tools import HumanTools

pytestmark = pytest.mark.anyio

COMMENTS = {"name": "comments", "label": "Comments", "kind": "long_text", "optional": True}
FORM = [
    {"name": "loads", "label": "Does it load?", "kind": "yes_no"},
    {"name": "region", "label": "Region", "kind": "choice", "options": ["eu", "us"]},
    {"name": "count", "label": "Count", "kind": "number"},
    {"name": "note", "label": "Note", "kind": "text", "optional": True},
    {"name": "screenshot", "label": "Screenshot", "kind": "file", "optional": True},
]


def reply(client: TestClient, task_id: str, action: str, **form: Any) -> int:
    files = form.pop("files", None)
    response = client.post(f"/tasks/{task_id}", data={"action": action, **form}, files=files)
    return response.status_code


async def test_inbox_opens_at_its_plain_address(client: TestClient) -> None:
    assert "Nothing to do." in client.get("/").text
    assert reply(client, "any", "done", text="Done") == 409


async def test_inbox_page_versions_its_static_links(client: TestClient) -> None:
    from importlib.metadata import version

    v = version("human-mcp")
    text = client.get("/").text
    assert f"/static/inbox.css?v={v}" in text
    assert f"/static/inbox.js?v={v}" in text


async def test_dev_mode_makes_the_browser_check_static_files_again(store: Store) -> None:
    client = TestClient(create_app(store, dev=True), base_url="http://127.0.0.1")

    response = client.get("/static/inbox.css")

    assert response.headers["cache-control"] == "no-cache"


async def test_inbox_policy_allows_only_its_own_scripts_and_styles(client: TestClient) -> None:
    headers = client.get("/").headers

    assert headers["Content-Security-Policy"] == (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    )
    assert headers["Referrer-Policy"] == "no-referrer"


async def test_inbox_page_turns_off_htmx_eval_and_foreign_requests(client: TestClient) -> None:
    page = client.get("/").text
    [config] = re.findall(r'<meta name="htmx-config" content=\'([^\']*)\'>', page)

    assert json.loads(config) == {
        "allowEval": False,
        "allowScriptTags": False,
        "selfRequestsOnly": True,
        "includeIndicatorStyles": False,
    }
    assert page.index("htmx-config") < page.index("htmx.min.js")


async def test_inbox_responses_carry_the_security_headers(client: TestClient) -> None:
    for path in ("/", "/health", "/missing"):
        headers = client.get(path).headers
        assert all(headers[name] == value for name, value in SECURITY_HEADERS.items())


async def test_inbox_turns_away_other_hosts(client: TestClient) -> None:
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 400


@pytest.mark.parametrize(
    "headers",
    [
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
        {"Origin": "https://evil.example"},
        {"Origin": "http://localhost:9999"},
    ],
)
async def test_other_websites_cannot_answer_tasks(
    client: TestClient, agent: Agent, headers: dict[str, str]
) -> None:
    task_id = await agent.request()
    forged = {"action": "done", "text": "Forged"}

    assert client.post(f"/tasks/{task_id}", data=forged, headers=headers).status_code == 403
    assert (
        client.post("/capabilities", data={"summary": "Forged"}, headers=headers).status_code == 403
    )
    assert (
        client.post("/capabilities/forged", data={"notes": "x"}, headers=headers).status_code == 403
    )
    assert (await agent("get_human_task", task_id=task_id))["status"] == "pending"


@pytest.mark.parametrize(
    "headers",
    [
        {"Sec-Fetch-Site": "same-origin", "Origin": "https://inbox.tunnel.example"},
        {"Origin": "http://localhost"},
    ],
)
async def test_the_inbox_page_and_tunnels_to_it_can_answer_tasks(
    client: TestClient, agent: Agent, headers: dict[str, str]
) -> None:
    task_id = await agent.request()
    answer = {"action": "done", "text": "Done"}

    assert client.post(f"/tasks/{task_id}", data=answer, headers=headers).status_code == 200


async def test_inbox_answers_on_its_public_url_only_when_configured(
    store: Store, agent: Agent
) -> None:
    task_id = await agent.request()
    hosts = Config.model_validate({"public_url": "https://inbox.example.com/human"}).inbox_hosts
    public = "https://inbox.example.com"
    answer = {"action": "done", "text": "Done"}

    assert TestClient(create_app(store), base_url=public).get("/").status_code == 400
    assert (
        TestClient(create_app(store, hosts), base_url=public)
        .post(f"/tasks/{task_id}", data=answer, headers={"Origin": public})
        .status_code
        == 200
    )


async def test_agent_gets_the_result_the_human_submits(client: TestClient, agent: Agent) -> None:
    task_id = await agent.request()
    assert "Read the error rate" in client.get("/").text

    reply(client, task_id, "done", text="2% errors")

    result = await agent("wait_for_human", task_id=task_id)
    assert (result["status"], result["result_text"]) == ("done", "2% errors")
    assert "Nothing to do." in client.get("/").text


@pytest.mark.parametrize(
    ("session", "shown"),
    [
        ({"session": "5e55i0n-id", "session_label": "Release handoff"}, "Release handoff"),
        ({"session": "5e55i0n-id"}, "5e55i0"),
    ],
)
async def test_inbox_shows_which_session_asked(
    client: TestClient, agent: Agent, session: dict[str, str], shown: str
) -> None:
    await agent.request(cwd="~/git/shop", **session)

    assert f"claude-code · {shown} · ~/git/shop" in client.get("/").text


async def test_inbox_escapes_what_agents_write(client: TestClient, agent: Agent) -> None:
    await agent.request(title="<script>alert(1)</script>")

    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in client.get("/").text


async def test_commands_in_steps_get_a_copy_button(client: TestClient, agent: Agent) -> None:
    await agent.request(steps="Run:\n```sh\nmake check\n```")

    assert '<pre>make check</pre><button type="button" class="copy quiet">' in client.get("/").text


NESTED_REPLY = (
    "Post this reply:\n"
    "````markdown\n"
    "The `build` step failed with:\n\n"
    "```\nerror: missing file\n```\n\n"
    "Can you rerun it?\n"
    "````"
)


async def test_a_longer_fence_keeps_the_fences_inside_it(client: TestClient, agent: Agent) -> None:
    await agent.request(steps=NESTED_REPLY)

    page = client.get("/").text
    assert "<p>Post this reply:</p>" in page
    assert (
        "<pre>The `build` step failed with:\n\n```\nerror: missing file\n```\n\n"
        "Can you rerun it?</pre>"
    ) in page


async def test_human_remembers_a_new_capability_on_completion(
    client: TestClient, agent: Agent
) -> None:
    task_id = await agent.request()

    reply(client, task_id, "done", text="2% errors")

    [capability] = (await agent("list_human_capabilities"))["can"]
    assert capability["summary"] == "Read dashboards for shop"
    await agent.request(capability=capability["id"])
    assert "remember" not in client.get("/").text


async def test_only_done_and_cannot_save_a_capability(client: TestClient, agent: Agent) -> None:
    reply(client, await agent.request(), "not_now")
    reply(client, await agent.request(), "ask", question="Which region?")
    assert (await agent("list_human_capabilities"))["can"] == []

    reply(client, await agent.request(), "cannot")

    capabilities = await agent("list_human_capabilities")
    assert [c["summary"] for c in capabilities["cannot"]] == ["Read dashboards for shop"]


async def test_human_can_tell_the_agent_to_do_it_itself(client: TestClient, agent: Agent) -> None:
    task_id = await agent.request()
    page = client.get("/").text
    assert "Do it yourself" in page
    assert "I don't care" not in page

    assert reply(client, task_id, "agent_can", text="Check the logs") == 200

    result = await agent("wait_for_human", task_id=task_id)
    assert (result["status"], result["decline_kind"]) == ("declined", "agent_can")
    assert result["result_text"] == "Check the logs"
    assert (await agent("list_human_capabilities"))["can"] == []
    assert (await agent("list_human_capabilities"))["cannot"] == []


async def test_the_old_i_dont_care_action_is_gone(client: TestClient, agent: Agent) -> None:
    assert reply(client, await agent.request(), "dont_care") == 400


async def test_cannot_needs_a_second_click(client: TestClient, agent: Agent) -> None:
    await agent.request()

    page = client.get("/").text

    assert "data-confirm=" in page
    assert "I don't care" not in page


async def test_human_can_skip_a_task_for_now_without_a_reason(
    client: TestClient, agent: Agent
) -> None:
    task_id = await agent.request()

    assert reply(client, task_id, "not_now") == 200

    result = await agent("wait_for_human", task_id=task_id)
    assert (result["status"], result["decline_kind"]) == ("declined", "not_now")


async def test_human_edits_capabilities_by_hand(client: TestClient, agent: Agent) -> None:
    client.post("/capabilities", data={"summary": "Touch a security key", "can": "yes"})
    client.post("/capabilities", data={"summary": "Approve releases", "can": "no"})
    inbox = client.delete("/capabilities/touch-a-security-key").text

    capabilities = await agent("list_human_capabilities")
    assert (capabilities["can"], [c["id"] for c in capabilities["cannot"]]) == (
        [],
        ["approve-releases"],
    )
    assert "Approve releases" in inbox and "Touch a security key" not in inbox


async def test_human_leaves_notes_on_a_capability_for_agents(
    client: TestClient, agent: Agent
) -> None:
    client.post("/capabilities", data={"summary": "Run scripts on the ops box", "can": "no"})
    token = await agent.token()

    inbox = client.post(
        "/capabilities/run-scripts-on-the-ops-box", data={"notes": "I can't paste."}
    ).text

    capabilities = await agent("list_human_capabilities")
    assert capabilities["cannot"][0]["notes"] == "I can't paste."
    assert capabilities["token"] == token
    assert "I can&#39;t paste." in inbox


async def test_human_lists_what_agents_must_include_for_a_capability(
    client: TestClient, agent: Agent
) -> None:
    client.post("/capabilities", data={"summary": "Run scripts on the ops box", "can": "yes"})
    token = await agent.token()

    client.post(
        "/capabilities/run-scripts-on-the-ops-box",
        data={"required": "the script\n\n the account \n"},
    )

    capabilities = await agent("list_human_capabilities")
    assert capabilities["can"][0]["required"] == ["the script", "the account"]
    assert capabilities["token"] == token


async def test_human_cannot_list_more_than_ten_required_items(
    client: TestClient, agent: Agent
) -> None:
    client.post("/capabilities", data={"summary": "Run scripts on the ops box", "can": "yes"})
    too_many = "\n".join(f"item {number}" for number in range(11))

    response = client.post("/capabilities/run-scripts-on-the-ops-box", data={"required": too_many})

    assert response.status_code == 400
    assert (await agent("list_human_capabilities"))["can"][0]["required"] == []


async def test_task_card_shows_what_its_capability_requires(
    client: TestClient, agent: Agent
) -> None:
    client.post("/capabilities", data={"summary": "Run scripts on the ops box", "can": "yes"})
    client.post(
        "/capabilities/run-scripts-on-the-ops-box", data={"required": "the script\nthe account"}
    )
    await agent.request(capability="Run scripts on the ops box")
    await agent.request(capability="Read logs")

    page = client.get("/").text
    assert page.count("Required items:") == 1
    assert "Required items: the script · the account" in page


async def test_human_and_agent_talk_before_the_task_is_done(
    client: TestClient, agent: Agent
) -> None:
    task_id = await agent.request()

    reply(client, task_id, "ask", question="Which region?")
    asked = await agent("wait_for_human", task_id=task_id)
    await agent("reply_to_human", task_id=task_id, text="Ireland")

    page = client.get("/").text
    assert asked["status"] == "needs_info"
    assert re.search(r'Which region\?<span.*?</li><li class="agent">Ireland</li>', page)
    assert "The agent answered" in page
    assert "<fieldset>" in page
    assert '<a href="#capabilities">Capabilities</a>' in page
    assert "Send to agent" not in page


async def test_agent_changes_the_task_the_human_sent_back(client: TestClient, agent: Agent) -> None:
    task_id = await agent.request()
    reply(client, task_id, "ask", question="Make it a yes or no")

    revised = await agent(
        "revise_human_task",
        task_id=task_id,
        text="Now a yes or no",
        title="Is the error rate under 1%?",
        fields=[FORM[0]],
    )

    page = client.get("/").text
    assert (revised["id"], revised["status"]) == (task_id, "pending")
    assert "Is the error rate under 1%?" in page and 'name="field:loads"' in page
    assert re.search(
        r'Make it a yes or no<span.*?</li><li class="agent">Now a yes or no</li>', page
    )
    assert await agent.refused("revise_human_task", task_id=task_id, text="Again")


async def test_inbox_shows_when_the_agent_has_read_the_question(
    client: TestClient, agent: Agent
) -> None:
    task_id = await agent.request()
    reply(client, task_id, "ask", question="Which region?")
    unread = client.get("/").text

    await agent("get_human_task", task_id=task_id)

    assert "The agent must read your question" in unread
    assert "The agent has your question and will answer" in client.get("/").text


async def test_inbox_marks_each_question_the_agent_has_seen(
    client: TestClient, agent: Agent, clock: Clock
) -> None:
    task_id = await agent.request()
    reply(client, task_id, "ask", question="Which region?")
    await agent("reply_to_human", task_id=task_id, text="Ireland")
    clock.now += 1
    reply(client, task_id, "ask", question="Which account?")

    def receipts() -> list[str]:
        return re.findall(r'<span class="receipt">(\w+)</span>', client.get("/").text)

    assert receipts() == ["Seen", "Sent"]
    await agent("get_human_task", task_id=task_id)
    assert receipts() == ["Seen", "Seen"]


async def test_chat_button_bounces_until_a_chat_is_first_opened(store: Store, agent: Agent) -> None:
    client = TestClient(create_app(store), base_url="http://127.0.0.1")
    await agent.request()
    await agent.request()
    before = client.get("/").text

    client.post("/chat-opened")

    restarted = TestClient(create_app(store), base_url="http://127.0.0.1")
    assert before.count("dots bouncing") == 2
    assert "dots bouncing" not in client.get("/").text
    assert "dots bouncing" in restarted.get("/").text


async def test_agent_sees_an_attached_screenshot(client: TestClient, agent: Agent) -> None:
    task_id = await agent.request()

    reply(client, task_id, "done", text="See graph", files=[SCREENSHOT])

    [_, image] = (await agent.call("wait_for_human", task_id=task_id)).content
    assert isinstance(image, ImageContent) and image.mime_type == "image/png"


async def test_agent_gets_a_path_to_a_large_attachment(client: TestClient, store: Store) -> None:
    tools = HumanTools(store, Config(attachment_inline_max_bytes=8))
    log = ("files", ("errors.log", b"a long error log", "text/plain"))

    async with connect(tools) as agent:
        task_id = await agent.request()
        reply(client, task_id, "done", text="Attached", files=[log])
        result = await agent.call("wait_for_human", task_id=task_id)

    [path] = (result.structured_content or {})["files"]
    assert (Path(path).read_bytes(), len(result.content)) == (b"a long error log", 1)


async def test_agent_task_skips_an_attachment_that_vanished(
    client: TestClient, agent: Agent, tmp_path: Path
) -> None:
    task_id = await agent.request()
    reply(client, task_id, "done", text="Attached", files=[SCREENSHOT])
    [path] = (await agent("get_human_task", task_id=task_id))["files"]
    Path(path).unlink()
    # A dangling symlink stands in for a file deleted between the folder listing and stat.
    Path(path).symlink_to(tmp_path / "gone.png")

    result = await agent.call("get_human_task", task_id=task_id)

    assert (result.is_error, len(result.content)) == (False, 1)


async def test_files_with_the_same_name_are_all_kept(client: TestClient, agent: Agent) -> None:
    task_id = await agent.request()
    logs = [("files", ("app.log", content, "text/plain")) for content in (b"first", b"second")]

    reply(client, task_id, "done", text="Both", files=logs)

    files = (await agent("get_human_task", task_id=task_id))["files"]
    assert sorted(Path(path).read_bytes() for path in files) == [b"first", b"second"]


async def test_inbox_refuses_a_declared_oversize_without_reading_the_body() -> None:
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        raise AssertionError("the app must not run")

    async def receive() -> Message:
        raise AssertionError("the body must not be read")

    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    scope: Scope = {"type": "http", "headers": [(b"content-length", b"101")]}
    await BodyLimit(app, max_bytes=100)(scope, receive, send)

    assert sent[0]["status"] == 413


async def test_inbox_refuses_a_streamed_upload_over_the_limit(store: Store, agent: Agent) -> None:
    client = TestClient(create_app(store, max_upload_bytes=100), base_url="http://127.0.0.1")
    task_id = await agent.request()
    boundary = "streamed"
    head = f'--{boundary}\r\nContent-Disposition: form-data; name="action"\r\n\r\ndone\r\n'
    file = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="big.log"\r\n\r\n'
    )

    def body() -> Iterator[bytes]:
        yield head.encode()
        yield file.encode()
        yield from (b"x" * 50 for _ in range(4))
        yield f"\r\n--{boundary}--\r\n".encode()

    response = client.post(
        f"/tasks/{task_id}",
        content=body(),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )

    assert response.status_code == 413


async def test_inbox_refuses_too_many_files_at_once(client: TestClient, agent: Agent) -> None:
    task_id = await agent.request()
    many = [("files", (f"{n}.log", b"x", "text/plain")) for n in range(MAX_FILES + 1)]

    assert reply(client, task_id, "done", text="Here", files=many) == 400


async def test_a_link_in_the_files_folder_is_not_written_through(
    client: TestClient, agent: Agent, tmp_path: Path
) -> None:
    task_id = await agent.request()
    folder = tmp_path / "files" / task_id
    folder.mkdir(parents=True)
    (folder / "graph.png").symlink_to(tmp_path / "outside.png")

    reply(client, task_id, "done", text="Attached", files=[SCREENSHOT])

    assert not (tmp_path / "outside.png").exists()
    assert (folder / "graph-2.png").read_bytes() == PNG


async def test_agent_route_waits_for_the_task(
    client: TestClient, agent: Agent, clock: Clock
) -> None:
    task_id = await agent.request()
    route = f"/api/agent/tasks/{task_id}"

    waited = client.get(f"{route}?wait=600").json()
    assert waited.pop("wake") and waited == await agent("get_human_task", task_id=task_id)
    assert clock.now == 60
    assert client.get("/api/agent/tasks/unknown").status_code == 404
    assert client.get(f"{route}?wait=nan").status_code == 400


@pytest.mark.parametrize("action, field", [("done", "text"), ("ask", "question")])
async def test_human_cannot_send_an_empty_answer(
    client: TestClient, agent: Agent, action: str, field: str
) -> None:
    assert reply(client, await agent.request(), action, **{field: " "}) == 400


async def test_a_task_that_asks_for_nothing_is_answered_by_done(
    client: TestClient, agent: Agent
) -> None:
    task_id = await agent.request(needed=None)

    assert reply(client, task_id, "done") == 200
    assert (await agent("get_human_task", task_id=task_id))["status"] == "done"


async def test_human_can_finish_with_only_a_file_or_decline_without_words(
    client: TestClient, agent: Agent
) -> None:
    done, declined = [await agent.request() for _ in range(2)]

    assert reply(client, done, "done", files=[SCREENSHOT]) == 200
    assert reply(client, declined, "cannot") == 200


async def test_human_is_warned_before_sending_a_secret(client: TestClient, agent: Agent) -> None:
    task_id = await agent.request()
    text = "Logged in with token=hunter2hunter2"

    warning = client.post(f"/tasks/{task_id}", data={"action": "done", "text": text})
    reply(client, task_id, "done", text=text, secrets="mask")

    assert warning.headers["HX-Retarget"] == f"#secrets-{task_id}"
    assert "<mark>token=hunter2hunter2</mark>" in warning.text
    assert (await agent("get_human_task", task_id=task_id))["result_text"] == (
        "Logged in with [masked]"
    )


async def test_inbox_asks_for_each_form_field(client: TestClient, agent: Agent) -> None:
    await agent.request(fields=FORM)

    page = client.get("/").text
    assert '<input type="radio" name="field:loads" value="yes" required>' in page
    assert '<input type="number" step="any" name="field:count" required>' in page
    assert '<input type="text" name="field:note">' in page
    assert "<span>Comments<small>optional</small></span>" in page


async def test_agents_comment_field_takes_the_place_of_the_comment_box(
    client: TestClient, agent: Agent
) -> None:
    await agent.request(fields=[COMMENTS])

    page = client.get("/").text
    assert page.count('<textarea name="text"') == 1
    assert ('<textarea name="text" required></textarea>') in page


async def test_agent_gets_the_answers_to_its_form(client: TestClient, agent: Agent) -> None:
    task_id = await agent.request(needed=None, fields=FORM)
    answers = {"field:loads": "no", "field:region": "eu", "field:count": "42"}
    screenshot = ("field:screenshot", ("page.png", PNG, "image/png"))

    reply(client, task_id, "done", **answers, files=[screenshot])

    result = await agent("get_human_task", task_id=task_id)
    assert result["answers"] == {
        "loads": False,
        "region": "eu",
        "count": 42,
        "screenshot": result["files"],
    }


async def test_comment_field_holds_the_comment_or_the_reason_it_was_skipped(
    client: TestClient, agent: Agent
) -> None:
    form = [FORM[0], COMMENTS]
    answered, skipped = [await agent.request(needed=None, fields=form) for _ in range(2)]

    reply(client, answered, "done", text="Looks fine", **{"field:loads": "yes"})
    reply(client, skipped, "not_now", text="The page is down")

    done = await agent("get_human_task", task_id=answered)
    assert (done["answers"]["comments"], done["result_text"]) == ("Looks fine", "")
    assert (await agent("get_human_task", task_id=skipped))["result_text"] == "The page is down"


@pytest.mark.parametrize(
    "answers",
    [
        {"field:region": "eu", "field:count": "1"},
        {"field:loads": "yes", "field:region": "asia", "field:count": "1"},
        {"field:loads": "yes", "field:region": "eu", "field:count": "many"},
    ],
)
async def test_form_needs_valid_answers_to_required_fields(
    client: TestClient, agent: Agent, answers: dict[str, str]
) -> None:
    assert reply(client, await agent.request(fields=FORM), "done", **answers) == 400


async def test_inbox_sends_a_fresh_copy_only_when_it_changes() -> None:
    pages = iter(["one", "one", "two"])
    pauses: list[None] = []

    async def pause() -> None:
        pauses.append(None)

    stream = updates(lambda: next(pages), pause)

    assert [await anext(stream), await anext(stream)] == ["one", "two"]
    assert len(pauses) == 2


async def test_inbox_streams_itself_to_the_page(client: TestClient, agent: Agent) -> None:
    await agent.request()

    with client.stream("GET", "/events") as events:
        event = list(itertools.takewhile(bool, events.iter_lines()))

    assert events.headers["X-Accel-Buffering"] == "no"
    assert event[0] == "event: inbox"
    assert "Read the error rate" in "".join(event)


async def test_inbox_shows_tasks_one_at_a_time_oldest_first(
    client: TestClient, agent: Agent, clock: Clock
) -> None:
    task_ids = []
    for number in (1, 2, 3):
        task_ids.append(await agent.request(title=f"Task {number}"))
        clock.now += 1
    first, second, third = task_ids

    page = client.get("/").text

    assert page.index(f'id="{first}"') < page.index(f'id="{second}"') < page.index(f'id="{third}"')
    assert "2 of 3" in page
    assert f'<a class="previous" href="#{first}"' in page
    assert f'<a class="next" href="#{third}"' in page


async def test_inbox_queues_tasks_of_the_same_capability_together(
    client: TestClient, agent: Agent, clock: Clock
) -> None:
    reviews = "Review PRs in example/shop"
    task_ids = []
    for capability in (reviews, "Read dashboards", reviews):
        task_ids.append(await agent.request(capability=capability))
        clock.now += 1
    review, dashboard, second_review = task_ids

    page = client.get("/").text

    order = [page.index(f'id="{task_id}"') for task_id in (review, second_review, dashboard)]
    assert order == sorted(order)
    assert f'<div class="kind">{reviews}</div>' in page


async def test_a_lone_task_has_no_queue_to_step_through(client: TestClient, agent: Agent) -> None:
    await agent.request()

    assert "1 of 1" not in client.get("/").text


async def test_recent_tasks_and_capabilities_open_from_small_links(
    client: TestClient, agent: Agent
) -> None:
    page = client.get("/").text

    assert 'href="#recent"' in page and 'id="recent"' in page
    assert 'href="#capabilities"' in page and 'id="capabilities"' in page


async def test_links_in_task_text_open_in_a_new_tab(client: TestClient, agent: Agent) -> None:
    await agent.request(
        why="See https://example.test/a?b=1&c=2.",
        steps="Run:\n```\ncurl https://example.test/raw\n```",
    )

    page = client.get("/").text

    assert (
        '<a href="https://example.test/a?b=1&amp;c=2" target="_blank" rel="noopener noreferrer"'
        ' class="agent-link" title="Link written by the agent">'
        "https://example.test/a?b=1&amp;c=2</a>." in page
    )
    assert "<pre>curl https://example.test/raw</pre>" in page


async def test_markdown_links_show_their_label_and_real_host(
    client: TestClient, agent: Agent
) -> None:
    await agent.request(
        steps="1. Open the [`new` <docs>](https://example.com/docs_(v2)?a=b).",
        why="[https://example.com](https://example.com@example.org/x)",
    )

    page = client.get("/").text

    assert (
        'Open the <a href="https://example.com/docs_(v2)?a=b" target="_blank"'
        ' rel="noopener noreferrer" class="agent-link" title="Link written by the agent"'
        ' data-host="example.com"><code>new</code> &lt;docs&gt;</a>.' in page
    )
    assert ">https://example.com](https://example.com@example.org/x</a>)" in page


async def test_only_web_links_are_linked_and_the_rest_stays_escaped(
    client: TestClient, agent: Agent
) -> None:
    await agent.request(why='javascript:alert(1) <b>https://example.test/"onmouseover=x</b>')

    page = client.get("/").text

    assert 'href="javascript' not in page
    assert "&lt;b&gt;" in page
    assert '<a href="https://example.test/"' in page


async def test_inline_markdown_is_formatted_and_stays_escaped(
    client: TestClient, agent: Agent
) -> None:
    await agent.request(why="**Never run `<b> https://example.test/x`** in src/**/*.ts or lib/**")

    page = client.get("/").text

    assert (
        "<strong>Never run <code>&lt;b&gt; https://example.test/x</code></strong>"
        " in src/**/*.ts or lib/**" in page
    )


async def test_inbox_keeps_tasks_no_agent_is_waiting_on(
    client: TestClient, agent: Agent, clock: Clock
) -> None:
    task_id = await agent.request()
    assert "The agent is gone" not in client.get("/").text
    clock.now += ORPHANED_SECONDS + 1

    page = client.get("/").text

    assert f'<article class="task" id="{task_id}"' in page
    assert "The agent is gone" in page


async def test_inbox_knows_no_agent_waits_on_an_abandoned_task(
    store: Store, agent: Agent, clock: Clock
) -> None:
    await agent.request()
    clock.now += ORPHANED_SECONDS - 1
    [waited] = store.inbox()
    clock.now += 2
    [abandoned] = store.inbox()

    assert waited.agent_waiting and not abandoned.agent_waiting


async def test_a_watching_add_on_keeps_its_task_claimed(
    client: TestClient, store: Store, agent: Agent, clock: Clock
) -> None:
    task_id = await agent.request()
    clock.now += ORPHANED_SECONDS
    client.get(f"/api/agent/tasks/{task_id}?wait=60")

    [task] = store.inbox()
    assert task.agent_waiting


async def test_inbox_knows_no_agent_read_the_question(
    store: Store, agent: Agent, clock: Clock
) -> None:
    task_id = await agent.request()
    clock.now += ORPHANED_SECONDS
    store.ask(task_id, "Which region?")
    [asked] = store.inbox()
    clock.now += ORPHANED_SECONDS + 1
    [unread] = store.inbox()

    assert asked.agent_waiting and not unread.agent_waiting


async def file_work(store: Store, agent: Agent) -> None:
    await file_reviews(agent)
    first = await agent.request()
    store.complete(first, "Done")
    await agent.request(after=first)
    store.ask(await agent.request(), "Which region?")


async def test_the_inbox_takes_the_same_queries_however_many_tasks_it_shows(
    store: Store, agent: Agent
) -> None:
    statements: list[str] = []
    event.listen(
        store._sessions.kw["bind"],
        "before_cursor_execute",
        lambda *execution: statements.append(execution[2]),
    )
    counts = []
    for _ in range(2):
        await file_work(store, agent)
        statements.clear()
        store.inbox()
        counts.append(len(statements))

    assert counts[0] == counts[1]


async def test_the_store_looks_only_in_the_folders_of_tasks_with_files(
    store: Store, agent: Agent, monkeypatch: pytest.MonkeyPatch
) -> None:
    for _ in range(3):
        await agent.request()
    answered = await agent.request()
    store.complete(answered, "Done", [Upload("graph.png", PNG)])
    looked: list[str] = []
    glob, iterdir = Path.glob, Path.iterdir

    def look(folder: Path, *args: Any) -> Iterator[Path]:
        looked.append(folder.name)
        return glob(folder, *args)

    def scan(folder: Path) -> Iterator[Path]:
        looked.append(folder.name)
        return iterdir(folder)

    monkeypatch.setattr(Path, "glob", look)
    monkeypatch.setattr(Path, "iterdir", scan)

    [*_, done] = store.inbox()
    task = store.task(answered)

    assert task
    assert (looked, [Path(path).name for path in done.files + task.files]) == (
        ["files", answered, answered],
        ["graph.png", "graph.png"],
    )


async def test_human_lists_and_edits_what_the_agent_does_itself(
    client: TestClient, agent: Agent
) -> None:
    client.post("/capabilities", data={"summary": "Read the build logs", "can": "agent"})

    page = client.get("/").text
    assert "Do it yourself" in page
    assert 'value="agent"' in page
    capabilities = await agent("list_human_capabilities")
    assert [each["id"] for each in capabilities["agent_can"]] == ["read-the-build-logs"]
    assert (capabilities["can"], capabilities["cannot"]) == ([], [])

    client.post("/capabilities", data={"summary": "Read the build logs", "can": "yes"})

    capabilities = await agent("list_human_capabilities")
    assert capabilities["agent_can"] == []
    assert [each["id"] for each in capabilities["can"]] == ["read-the-build-logs"]


async def test_inbox_lists_tasks_in_the_order_they_were_filed(
    store: Store, agent: Agent, clock: Clock
) -> None:
    clock.now = 10
    late = await agent.request(title="Late")
    clock.now = 5
    early = await agent.request(title="Early")
    other = await agent.request(title="Other")

    assert [task.id for task in store.inbox()] == [early, other, late]


async def test_inbox_ages_a_task_by_the_time_since_it_was_filed(
    store: Store, agent: Agent, clock: Clock
) -> None:
    clock.now = 100
    await agent.request()
    clock.now += 30

    [task] = store.inbox()

    assert task.age_seconds == 30


async def test_a_script_file_shows_as_a_code_block_on_the_task_and_each_item(
    client: TestClient, store: Store, tmp_path: Path
) -> None:
    long = tmp_path / "long.sh"
    long.write_text("echo '<b>'\n" + "#" * 9000)
    own = tmp_path / "own.sh"
    own.write_text("echo own-script")
    empty = tmp_path / "empty.sh"
    empty.touch()

    async with connect(HumanTools(store, Config(), reads_files=True)) as agent:
        receipt = await agent(
            "request_human",
            capability="Run scripts",
            title="Run both",
            token=await agent.token(),
            script_file=str(long),
            items=[
                {"title": "Shared"},
                {"title": "Own", "script_file": str(own)},
                {"title": "Empty", "script_file": str(empty)},
            ],
        )
        read = await agent("get_human_task", task_id=receipt["id"])

    page = client.get("/").text
    assert page.count("<pre>echo &#39;&lt;b&gt;&#39;\n" + "#" * 9000 + "</pre>") == 1
    assert page.count("<pre>echo own-script</pre>") == 1
    assert "#" * 100 not in json.dumps(read)
