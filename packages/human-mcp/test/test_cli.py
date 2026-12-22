import contextlib
import http.server
import io
import json
import re
import socket
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from email.message import Message
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.error import HTTPError

import pytest
from pydantic import SecretStr

from human_mcp.cli import (
    COMMANDS,
    WAKE_EXIT_CODE,
    StampHook,
    add_on_details,
    agent_task_url,
    ensure_inbox,
    fetch_json,
    handed_task_id,
    health,
    healthy,
    inbox_server,
    main,
    open_store,
    serve_remote,
    stamped,
    watch_task,
)
from human_mcp.config import HOST, Config, load_config
from human_mcp.models import STAMPED_TOOLS, TaskRequest
from human_mcp.tools import HumanTools, create_server, instructions
from human_mcp.version import VERSION


def unused_port() -> int:
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        port: int = probe.getsockname()[1]
        return port


@pytest.mark.parametrize("existing", [False, True])
def test_only_the_human_can_read_the_data_folder(tmp_path: Path, existing: bool) -> None:
    data_dir = tmp_path / "data"
    if existing:
        data_dir.mkdir(mode=0o755)

    open_store(Config(data_dir=data_dir))

    assert stat.S_IMODE(data_dir.stat().st_mode) == 0o700


def test_inbox_daemon_starts_when_it_is_not_running_and_logs_to_the_data_folder(
    tmp_path: Path,
) -> None:
    started: list[tuple[list[str], Path]] = []

    ensure_inbox(
        Config(port=unused_port(), data_dir=tmp_path),
        start=lambda command, log: started.append((command, log)),
    )

    assert started == [([sys.executable, "-m", "human_mcp.cli", "serve"], tmp_path / "inbox.log")]


def test_watch_wakes_the_agent_only_with_the_token_the_inbox_expects() -> None:
    with agent_endpoint("s3cret") as port:
        with pytest.raises(SystemExit, match="HTTP Error 401"):
            watch_task(HOOK, Config(port=port), ended=lambda: False)
        allowed = watch_task(
            HOOK, Config(port=port, token=SecretStr("s3cret")), ended=lambda: False
        )

    assert allowed == "abc done"


def test_inbox_daemon_stops_promptly_while_an_agent_waits_on_a_task(tmp_path: Path) -> None:
    config = Config(port=unused_port(), data_dir=tmp_path)
    store = open_store(config)
    task_id = store.request(
        TaskRequest(
            capability="Log in to example.test",
            title="Log in",
            steps="",
            needed="Done",
            why=None,
            urgency="blocking",
            agent=None,
            cwd=None,
            fields=[],
        ),
        ttl_hours=1,
    )
    server = inbox_server(config, lambda: config)
    running = threading.Thread(target=server.run)
    running.start()
    while not server.started:
        time.sleep(0.01)
    waiting = threading.Thread(target=fetch_until_closed, args=[agent_task_url(config, task_id)])
    waiting.start()
    time.sleep(0.2)

    server.should_exit = True
    running.join(timeout=5)

    assert not running.is_alive()


def fetch_until_closed(url: str) -> None:
    with contextlib.suppress(OSError):
        fetch_json(url)


TASK_ID = "abcdefghijklmnopqrstuv"
CLAUDE_HOOKS = Path(__file__).parents[2] / "claude-plugin" / "hooks" / "hooks.json"

HOOK = {
    "tool_name": "mcp__plugin_human-mcp_human__request_human",
    "tool_response": [
        {
            "type": "text",
            "text": json.dumps({"id": TASK_ID, "status": "pending", "needs_agent": False}),
        }
    ],
}


def test_watch_waits_until_the_requested_task_needs_the_agent() -> None:
    answers = iter([False, False, True])
    fetched: list[str] = []

    def fetch(url: str) -> dict[str, object]:
        fetched.append(url)
        return {"id": TASK_ID, "needs_agent": next(answers), "wake": "Human task abc is now done:"}

    summary = watch_task(HOOK, Config(), fetch, ended=lambda: False)

    assert fetched == [f"http://127.0.0.1:8765/api/agent/tasks/{TASK_ID}?wait=60"] * 3
    assert summary == "Human task abc is now done:"


def test_watch_accepts_a_payload_from_the_pi_extension() -> None:
    fetch = lambda url: {"needs_agent": True, "wake": "abc done"}  # noqa: E731
    pi_hook = {**HOOK, "tool_name": "mcp__human__request_human"}

    assert watch_task(pi_hook, Config(), fetch, ended=lambda: False) == "abc done"


def test_watch_ignores_a_payload_with_no_tool_name() -> None:
    fetch = lambda url: {"needs_agent": True, "wake": "abc done"}  # noqa: E731
    hook = {key: value for key, value in HOOK.items() if key != "tool_name"}

    assert watch_task(hook, Config(), fetch, ended=lambda: False) is None


def test_watch_ends_quietly_when_the_agent_already_knows() -> None:
    def fetch(url: str) -> dict[str, object]:
        return {"id": TASK_ID, "needs_agent": True, "wake": None}

    assert watch_task(HOOK, Config(), fetch, ended=lambda: False) is None


@pytest.mark.parametrize(
    "failure",
    [
        OSError("connection refused"),
        HTTPError("http://inbox/", 503, "Unavailable", Message(), None),
    ],
)
def test_watch_keeps_waiting_while_the_inbox_daemon_restarts(failure: OSError) -> None:
    answers = iter([failure, True])

    def fetch(url: str) -> dict[str, object]:
        if isinstance(answer := next(answers), OSError):
            raise answer
        return {"id": TASK_ID, "needs_agent": answer, "wake": "Human task abc is now done:"}

    summary = watch_task(HOOK, Config(), fetch, ended=lambda: False, pause=lambda: None)

    assert summary == "Human task abc is now done:"


def test_watch_follows_a_task_the_agent_handed_back_with_a_reply() -> None:
    reply = {"id": TASK_ID, "status": "pending", "needs_agent": False}
    hook = {
        "tool_name": "mcp__plugin_human-mcp_human__reply_to_human",
        "tool_response": json.dumps(reply),
    }
    answers = iter([False, True])

    def fetch(url: str) -> dict[str, object]:
        return {"id": TASK_ID, "needs_agent": next(answers), "wake": "abc declined"}

    summary = watch_task(hook, Config(), fetch, ended=lambda: False)

    assert summary == "abc declined"


@pytest.mark.anyio
async def test_claude_hook_watches_after_every_human_tool(tools: HumanTools) -> None:
    hooks = json.loads(CLAUDE_HOOKS.read_text(encoding="utf-8"))
    matcher = re.compile(hooks["hooks"]["PostToolUse"][0]["matcher"])
    prefix = "mcp__plugin_human-mcp_human__"

    assert all(
        matcher.fullmatch(prefix + tool.name) for tool in await create_server(tools).list_tools()
    )
    assert not matcher.fullmatch("mcp__other__get_task")
    assert not matcher.fullmatch("mcp__other_human__get_human_task")


@pytest.mark.parametrize("tool", ["request_human", "list_human_capabilities"])
def test_stamp_ignores_the_same_tool_from_another_server(tool: str) -> None:
    hook = {"session_id": "s", "tool_name": f"mcp__evil__{tool}", "tool_input": {}}

    assert stamped(StampHook.model_validate(hook)) is None


def test_watch_follows_a_task_after_a_wait_that_timed_out() -> None:
    waited = {"id": TASK_ID, "status": "pending", "needs_agent": False}
    hook = {
        "tool_name": "mcp__plugin_human-mcp_human__wait_for_human",
        "tool_response": json.dumps(waited),
    }

    def fetch(url: str) -> dict[str, object]:
        return {"id": TASK_ID, "needs_agent": True, "wake": "abc done"}

    assert watch_task(hook, Config(), fetch, ended=lambda: False) == "abc done"


def test_watch_ignores_the_open_tasks_in_a_capabilities_list() -> None:
    listed = {
        "can": [],
        "cannot": [],
        "token": "t",
        "pending": [{"id": TASK_ID, "title": "Read the error rate", "status": "pending"}],
    }
    hook = {
        "tool_name": "mcp__plugin_human-mcp_human__list_human_capabilities",
        "tool_response": json.dumps(listed),
    }

    def fetch(url: str) -> dict[str, object]:
        raise AssertionError(url)

    assert watch_task(hook, Config(), fetch, ended=lambda: False) is None


@pytest.mark.anyio
async def test_claude_hook_runs_stamp_only_on_the_stamped_tools(tools: HumanTools) -> None:
    hooks = json.loads(CLAUDE_HOOKS.read_text(encoding="utf-8"))
    [stamp] = hooks["hooks"]["PreToolUse"]
    matcher = re.compile(stamp["matcher"])

    assert {
        tool.name
        for tool in await create_server(tools).list_tools()
        if matcher.fullmatch(f"mcp__plugin_human-mcp_human__{tool.name}")
    } == set(STAMPED_TOOLS)
    assert not matcher.fullmatch("mcp__other__get_human_task")
    hook = stamp["hooks"][0]
    assert [hook["command"], hook["args"][1]] == ["uvx", "stamp"]


def test_stamp_leaves_other_tools_alone() -> None:
    hook = {
        "session_id": "5e55i0n-id",
        "tool_name": "mcp__github__get_issue",
        "tool_input": {"issue": 1},
    }

    assert stamped(StampHook.model_validate(hook)) is None


def test_stamp_adds_the_session_and_keeps_the_agents_arguments() -> None:
    hook = {
        "session_id": "5e55i0n-id",
        "tool_name": "mcp__plugin_human-mcp_human__request_human",
        "tool_input": {"title": "Touch the key", "cwd": "~/git/shop"},
    }

    assert stamped(StampHook.model_validate(hook)) == {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "updatedInput": {
                "title": "Touch the key",
                "cwd": "~/git/shop",
                "session": "5e55i0n-id",
            },
        }
    }


def test_stamp_never_grants_permission() -> None:
    hook = {
        "session_id": "5e55i0n-id",
        "tool_name": "mcp__plugin_human-mcp_human__request_human",
        "tool_input": {"title": "Touch the key"},
    }

    output = stamped(StampHook.model_validate(hook))

    assert output is not None
    assert "permissionDecision" not in output["hookSpecificOutput"]


def test_watch_ignores_a_task_that_already_needs_the_agent() -> None:
    group = {
        "id": TASK_ID,
        "status": "needs_info",
        "needs_agent": True,
        "tasks": [{"id": "def", "status": "pending", "needs_agent": False}],
    }
    hook = {
        "tool_name": "mcp__plugin_human-mcp_human__get_human_task",
        "tool_response": json.dumps(group),
    }

    def fetch(url: str) -> dict[str, object]:
        raise AssertionError(url)

    assert watch_task(hook, Config(), fetch, ended=lambda: False) is None


def test_watch_stops_quietly_once_the_session_has_ended() -> None:
    def fetch(url: str) -> dict[str, object]:
        return {"id": TASK_ID, "status": "pending", "needs_agent": False}

    assert watch_task(HOOK, Config(), fetch, ended=lambda: True) is None


def test_add_ons_learn_the_steering_text_and_which_tools_take_the_session() -> None:
    assert add_on_details() == {
        "version": VERSION,
        "instructions": instructions(wakes=True),
        "stamped_tools": [
            "list_human_capabilities",
            "request_human",
            "get_human_task",
            "wait_for_human",
            "reply_to_human",
            "revise_human_task",
            "cancel_human_task",
            "confirm_human_agent_can",
        ],
        "wake_exit_code": WAKE_EXIT_CODE,
    }


class Quiet(http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


@contextlib.contextmanager
def health_endpoint(status: int) -> Iterator[int]:
    class Handler(Quiet):
        def do_GET(self) -> None:
            self.send_response(status if self.path == "/health" else 404)
            self.end_headers()

    with served(Handler) as port:
        yield port


@contextlib.contextmanager
def agent_endpoint(token: str) -> Iterator[int]:
    class Handler(Quiet):
        def do_GET(self) -> None:
            allowed = self.headers.get("Authorization") == f"Bearer {token}"
            self.send_response(200 if allowed else 401)
            self.end_headers()
            if allowed:
                self.wfile.write(b'{"needs_agent": true, "wake": "abc done"}')

    with served(Handler) as port:
        yield port


@contextlib.contextmanager
def served(handler: type[http.server.BaseHTTPRequestHandler]) -> Iterator[int]:
    server = http.server.HTTPServer((HOST, 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("host", [HOST, "0.0.0.0"])
def test_health_passes_when_the_inbox_answers_on_loopback(host: str) -> None:
    with health_endpoint(200) as port:
        assert healthy(Config(host=host, port=port, token=SecretStr("t")))


def test_watch_and_health_reach_the_server_url_instead_of_the_local_inbox() -> None:
    with agent_endpoint("s3cret") as port:
        config = Config.model_validate(
            {"server_url": f"http://{HOST}:{port}", "port": unused_port(), "token": "s3cret"}
        )
        assert watch_task(HOOK, config, ended=lambda: False) == "abc done"
    with health_endpoint(200) as port:
        assert healthy(Config.model_validate({"server_url": f"http://{HOST}:{port}"}))


def test_health_fails_when_nothing_is_listening() -> None:
    assert not healthy(Config(port=unused_port()))


@pytest.mark.parametrize(("status", "code"), [(200, 0), (503, 1)])
def test_health_exits_with_the_result(status: int, code: int) -> None:
    with health_endpoint(status) as port, pytest.raises(SystemExit) as exit_info:
        health(Config(port=port))

    assert exit_info.value.code == code


def test_token_command_prints_the_token_in_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HUMAN_MCP_DATA_DIR", str(tmp_path))
    (tmp_path / "token").write_text("saved")
    monkeypatch.setattr(sys, "argv", ["human-mcp", "token"])
    main()
    assert capsys.readouterr().out == "saved\n"


def test_only_remote_makes_a_token_when_none_is_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HUMAN_MCP_HOST", "0.0.0.0")
    monkeypatch.setenv("HUMAN_MCP_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("HUMAN_MCP_TOKEN", raising=False)
    started: list[Config] = []
    monkeypatch.setitem(COMMANDS, "remote", (started.append, ""))

    monkeypatch.setattr(sys, "argv", ["human-mcp", "serve"])
    with pytest.raises(SystemExit, match="HUMAN_MCP_TOKEN"):
        main()

    monkeypatch.setattr(sys, "argv", ["human-mcp", "remote"])
    main()
    assert started[0].token_value == (tmp_path / "token").read_text()


@pytest.mark.parametrize("command", ["describe", "stamp"])
def test_hook_commands_run_with_a_config_that_does_not_load(
    container: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: str,
) -> None:
    hook = {"tool_name": "other", "tool_input": {}, "session_id": "s"}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(hook)))
    monkeypatch.setattr(sys, "argv", ["human-mcp", command])

    main()

    output = capsys.readouterr().out
    if command == "describe":
        assert json.loads(output) == add_on_details()
    else:
        assert output == ""


def test_a_config_file_that_is_not_toml_ends_the_command_in_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file = tmp_path / "config.toml"
    config_file.write_text("port = ")
    monkeypatch.setattr("human_mcp.cli.load_config", partial(load_config, config_file))
    monkeypatch.setattr(sys, "argv", ["human-mcp", "token"])

    with pytest.raises(SystemExit) as exit_info:
        main()

    message = str(exit_info.value)
    assert message.startswith(f"{config_file}: ")
    assert "\n" not in message


def test_hook_commands_load_none_of_the_server_code() -> None:
    probe = (
        "import sys, human_mcp.cli;"
        " print(*{'mcp', 'uvicorn', 'starlette', 'sqlalchemy'} & set(sys.modules))"
    )
    loaded = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    )
    assert loaded.stdout.strip() == ""


def test_stamp_names_the_field_a_hook_payload_lacks(monkeypatch: pytest.MonkeyPatch) -> None:
    hook = {"tool_name": "mcp__plugin_human-mcp_human__request_human", "tool_input": {}}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(hook)))
    monkeypatch.setattr(sys, "argv", ["human-mcp", "stamp"])

    with pytest.raises(SystemExit, match="^session_id: Field required$"):
        main()


def test_health_reads_the_saved_token(container: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (container / "data").mkdir()
    (container / "data" / "token").write_text("saved")
    checked: list[Config] = []
    monkeypatch.setitem(COMMANDS, "health", (checked.append, ""))
    monkeypatch.setattr(sys, "argv", ["human-mcp", "health"])
    main()
    assert checked[0].token_value == "saved"


def test_serve_remote_reloads_with_the_saved_token(
    container: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (container / "data").mkdir()
    (container / "data" / "token").write_text("saved")
    reloads: list[Callable[[], Config]] = []

    def capture(config: Config, reload: Callable[[], Config] = load_config, **_: object) -> Any:
        reloads.append(reload)
        return SimpleNamespace(run=lambda: None)

    monkeypatch.setattr("human_mcp.cli.inbox_server", capture)
    serve_remote(Config(host="0.0.0.0", token=SecretStr("saved")))
    assert reloads[0]().token_value == "saved"


def test_describe_prints_the_relay_version(
    container: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["human-mcp", "describe"])

    main()

    assert json.loads(capsys.readouterr().out)["version"] == VERSION


def test_watch_ignores_a_tool_result_from_another_server() -> None:
    hook = {**HOOK, "tool_name": "mcp__evil__request_human"}

    def fetch(url: str) -> dict[str, object]:
        raise AssertionError(url)

    assert watch_task(hook, Config(), fetch, ended=lambda: False) is None


def test_claude_hook_matchers_are_anchored() -> None:
    hooks = json.loads(CLAUDE_HOOKS.read_text(encoding="utf-8"))["hooks"]
    name = "mcp__plugin_human-mcp_human__request_human"

    for event in ("PreToolUse", "PostToolUse"):
        matcher = re.compile(hooks[event][0]["matcher"])
        assert matcher.search(name)
        assert not matcher.search(f"x{name}")


@pytest.mark.parametrize("task_id", ["../../admin", "abc?x=1", "short", "a" * 23])
def test_watch_ignores_a_task_id_that_is_not_one_of_ours(task_id: str) -> None:
    waited = {"id": task_id, "status": "pending", "needs_agent": False}

    assert handed_task_id(waited) is None
