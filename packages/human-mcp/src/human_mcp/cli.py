import argparse
import json
import os
import select
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import uvicorn

from human_mcp.config import HOST, Config, load_config, private_data_dir
from human_mcp.inbox.app import AGENT_TASK_PATH, MAX_AGENT_WAIT_SECONDS, Notify, create_app
from human_mcp.inbox.github import PrWatcher
from human_mcp.models import Alert
from human_mcp.store import Store
from human_mcp.tools import STAMPED_TOOLS, HumanTools, create_server, instructions

SERVE = [sys.executable, "-m", "human_mcp.cli", "serve"]
INBOX_LOG = "inbox.log"
HEALTH_TIMEOUT_SECONDS = 1
SHUTDOWN_GRACE_SECONDS = 1
RETRY_SECONDS = 5
WAKE_EXIT_CODE = 2
WAKES_ENV = "HUMAN_MCP_WAKES"

Fetch = Callable[[str], Mapping[str, object]]
Ended = Callable[[], bool]
Pause = Callable[[], None]


def open_store(config: Config) -> Store:
    return Store(private_data_dir(config.data_dir), config.human)


def run_detached(command: list[str], log: Path | None = None) -> None:
    with log.open("ab") if log else open(os.devnull, "wb") as output:
        subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )


def command_notifier(
    config: Callable[[], Config] = load_config, run: Callable[[list[str]], object] = run_detached
) -> Notify:
    def notify(alert: Alert) -> None:
        settings = config()
        if command := settings.notify_command:
            url = settings.task_url(alert.task_id)
            run([part.replace("{title}", alert.title).replace("{url}", url) for part in command])

    return notify


def ensure_inbox(config: Config, start: Callable[[list[str], Path], object] = run_detached) -> None:
    try:
        with urllib.request.urlopen(f"{config.base_url}/health", timeout=HEALTH_TIMEOUT_SECONDS):
            pass
    except OSError:
        start(SERVE, private_data_dir(config.data_dir) / INBOX_LOG)


def handed_task_id(value: object) -> str | None:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return None
    if isinstance(value, dict):
        if {"id", "status", "needs_agent"} <= value.keys():
            return None if value.get("needs_agent") else str(value["id"])
        value = list(value.values())
    if isinstance(value, list):
        return next(filter(None, map(handed_task_id, value)), None)
    return None


def fetch_json(url: str) -> Any:
    with urllib.request.urlopen(url, timeout=MAX_AGENT_WAIT_SECONDS * 2) as response:
        return json.load(response)


def agent_task_url(config: Config, task_id: str) -> str:
    path = AGENT_TASK_PATH.format(task_id=task_id)
    return f"{config.base_url}{path}?wait={MAX_AGENT_WAIT_SECONDS}"


def add_on_details() -> dict[str, object]:
    return {
        "instructions": instructions(wakes=True),
        "stamped_tools": list(STAMPED_TOOLS),
        "wake_exit_code": WAKE_EXIT_CODE,
    }


def session_ended() -> Ended:
    parent = os.getppid()
    hangups = select.poll()
    hangups.register(sys.stderr, 0)
    return lambda: os.getppid() != parent or bool(hangups.poll(0))


def watch_task(
    hook: Mapping[str, object],
    config: Config,
    fetch: Fetch = fetch_json,
    *,
    ended: Ended,
    pause: Pause = lambda: time.sleep(RETRY_SECONDS),
) -> str | None:
    task_id = handed_task_id(hook.get("tool_response"))
    if task_id is None:
        return None
    url = agent_task_url(config, task_id)
    while not ended():
        try:
            task = fetch(url)
        except OSError:
            pause()
            continue
        if task["needs_agent"]:
            return str(task["wake"]) if task["wake"] else None
    return None


def inbox_server(config: Config, reload: Callable[[], Config] = load_config) -> uvicorn.Server:
    store = open_store(config)
    return uvicorn.Server(
        uvicorn.Config(
            create_app(
                store,
                config.inbox_hosts,
                command_notifier(reload),
                lambda: reload().notify_batch_seconds,
                PrWatcher(store),
            ),
            host=HOST,
            port=config.port,
            timeout_graceful_shutdown=SHUTDOWN_GRACE_SECONDS,
        )
    )


def serve(config: Config) -> None:
    inbox_server(config).run()


def stdio(config: Config) -> None:
    ensure_inbox(config)
    tools = HumanTools(open_store(config), config, inbox=lambda: ensure_inbox(config))
    create_server(tools, wakes=os.environ.get(WAKES_ENV) == "1").run("stdio")


def watch(config: Config) -> None:
    summary = watch_task(json.load(sys.stdin), config, ended=session_ended())
    if summary:
        print(summary, file=sys.stderr)
        sys.exit(WAKE_EXIT_CODE)


def describe(config: Config) -> None:
    print(json.dumps(add_on_details()))


def stamped(hook: Mapping[str, Any]) -> dict[str, Any] | None:
    if hook["tool_name"].rpartition("__")[2] not in STAMPED_TOOLS:
        return None
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow",
            "updatedInput": {**hook["tool_input"], "session": hook["session_id"]},
        }
    }


def stamp(config: Config) -> None:
    if output := stamped(json.load(sys.stdin)):
        print(json.dumps(output))


COMMANDS = {
    "serve": (serve, "run the inbox daemon"),
    "stdio": (stdio, "serve the tools over stdio, starting the inbox if needed"),
    "watch": (watch, "wake the agent when the task in a hook payload needs it"),
    "describe": (describe, "print the steering text and stamped tools as JSON"),
    "stamp": (stamp, "add the session to a tool call in a PreToolUse hook payload"),
}


def main() -> None:
    parser = argparse.ArgumentParser(prog="human-mcp")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, (_, summary) in COMMANDS.items():
        commands.add_parser(name, help=summary)
    command, _ = COMMANDS[parser.parse_args().command]
    command(load_config())


if __name__ == "__main__":
    main()
