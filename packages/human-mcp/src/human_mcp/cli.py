from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import select
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable, Mapping
from functools import partial
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.error import HTTPError
from urllib.parse import quote

import httpx2
from pydantic import BaseModel, ValidationError

from human_mcp.config import (
    AGENT_TASK_PATH,
    MAX_AGENT_WAIT_SECONDS,
    Config,
    ConfigError,
    load_config,
    private_data_dir,
    save_settings,
)
from human_mcp.models import STAMPED_TOOLS, Alert
from human_mcp.version import VERSION, VERSION_PATH

if TYPE_CHECKING:
    import uvicorn
    from starlette.applications import Starlette

    from human_mcp.inbox.app import Notify
    from human_mcp.store.store import Store

SERVE = [sys.executable, "-m", "human_mcp.cli", "serve"]
INBOX_LOG = "inbox.log"
HEALTH_TIMEOUT_SECONDS = 1
WEBHOOK_TIMEOUT_SECONDS = 10
SHUTDOWN_GRACE_SECONDS = 1
FETCH_TIMEOUT_SECONDS = MAX_AGENT_WAIT_SECONDS * 2
RETRY_SECONDS = 5
WAKE_EXIT_CODE = 2

Fetch = Callable[[str], Mapping[str, object]]
Ended = Callable[[], bool]
Pause = Callable[[], None]
AppFactory = Callable[["Store", Config, Callable[[], Config]], "Starlette"]


def open_store(config: Config) -> Store:
    from human_mcp.store.store import Store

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


def fill(value: Any, title: str, url: str) -> Any:
    if isinstance(value, str):
        return value.replace("{title}", title).replace("{url}", url)
    if isinstance(value, list):
        return [fill(item, title, url) for item in value]
    if isinstance(value, dict):
        return {key: fill(item, title, url) for key, item in value.items()}
    return value


def plain_text(text: str) -> str:
    cleaned = "".join(" " if character.isspace() else character for character in text)
    cleaned = "".join(character for character in cleaned if character.isprintable())
    return f" {cleaned}" if cleaned.startswith("-") else cleaned


def command_notifier(
    config: Callable[[], Config] = load_config, run: Callable[[list[str]], object] = run_detached
) -> Notify:
    def notify(alert: Alert) -> None:
        settings = config()
        if command := settings.notify_command:
            url = settings.task_url(alert.task_id)
            run(fill(command, plain_text(alert.title), url))

    return notify


def webhook_notifier(
    config: Callable[[], Config] = load_config, post: Callable[..., Any] = httpx2.post
) -> Notify:
    def notify(alert: Alert) -> None:
        settings = config()
        if webhook := settings.notify_webhook:
            url = settings.task_url(alert.task_id)
            body = fill(settings.notify_webhook_body, alert.title, url)
            response = post(str(webhook), json=body, timeout=WEBHOOK_TIMEOUT_SECONDS)
            if response.is_error:
                print(f"notify webhook failed: HTTP {response.status_code}", file=sys.stderr)

    return notify


def notify_all(*notifiers: Notify) -> Notify:
    def run(notifier: Notify, alert: Alert) -> None:
        try:
            notifier(alert)
        except Exception as error:
            print(f"notify failed: {error}", file=sys.stderr)

    def notify(alert: Alert) -> None:
        for notifier in notifiers:
            threading.Thread(target=run, args=(notifier, alert), daemon=True).start()

    return notify


def ensure_inbox(config: Config, start: Callable[[list[str], Path], object] = run_detached) -> None:
    if not healthy(config):
        start(SERVE, private_data_dir(config.data_dir) / INBOX_LOG)


def healthy(config: Config) -> bool:
    try:
        with urllib.request.urlopen(f"{config.client_url}/health", timeout=HEALTH_TIMEOUT_SECONDS):
            return True
    except OSError:
        return False


TASK_ID = re.compile(r"[A-Za-z0-9_-]{22}")
SERVER_TOOL_PREFIX = "mcp__plugin_human-mcp_human__"
PI_TOOL_PREFIX = "mcp__human__"


def handed_task_id(value: object) -> str | None:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return None
    if isinstance(value, dict):
        if {"id", "status", "needs_agent"} <= value.keys():
            task_id = str(value["id"])
            if value.get("needs_agent") or not TASK_ID.fullmatch(task_id):
                return None
            return task_id
        value = list(value.values())
    if isinstance(value, list):
        return next(filter(None, map(handed_task_id, value)), None)
    return None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        raise HTTPError(req.full_url, code, f"refused a redirect to {newurl}", headers, fp)


def fetch_json(url: str, token: str | None = None) -> Any:
    request = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {token}"} if token else {}
    )
    opener = urllib.request.build_opener(NoRedirect)
    with opener.open(request, timeout=FETCH_TIMEOUT_SECONDS) as response:
        return json.load(response)


def agent_task_url(config: Config, task_id: str) -> str:
    path = AGENT_TASK_PATH.format(task_id=quote(task_id, safe=""))
    return f"{config.client_url}{path}?wait={MAX_AGENT_WAIT_SECONDS}"


def add_on_details() -> dict[str, object]:
    from human_mcp.tools import instructions

    return {
        "version": VERSION,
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
    fetch: Fetch | None = None,
    *,
    ended: Ended,
    pause: Pause = lambda: time.sleep(RETRY_SECONDS),
) -> str | None:
    if not str(hook.get("tool_name", "")).startswith((SERVER_TOOL_PREFIX, PI_TOOL_PREFIX)):
        return None
    task_id = handed_task_id(hook.get("tool_response"))
    if task_id is None:
        return None
    url = agent_task_url(config, task_id)
    fetch = fetch or (lambda address: fetch_json(address, config.token_value))
    while not ended():
        try:
            task = fetch(url)
        except OSError as error:
            if isinstance(error, HTTPError) and error.code < HTTPStatus.INTERNAL_SERVER_ERROR:
                raise SystemExit(f"Can't watch {url}: {error}") from None
            pause()
            continue
        if task["needs_agent"]:
            return str(task["wake"]) if task["wake"] else None
    return None


def inbox_app(
    store: Store, config: Config, reload: Callable[[], Config], mcp: Starlette | None = None
) -> Starlette:
    from human_mcp.inbox.app import create_app
    from human_mcp.inbox.github import PrWatcher

    return create_app(
        store,
        config.inbox_hosts,
        notify_all(command_notifier(reload), webhook_notifier(reload)),
        lambda: reload().notify_batch_seconds,
        PrWatcher(store),
        mcp=mcp,
        token=config.token_value,
        origins=config.inbox_origins,
        max_upload_bytes=config.max_upload_bytes,
        dev=config.dev,
    )


def remote_app(
    store: Store, config: Config, reload: Callable[[], Config] = load_config
) -> Starlette:
    from mcp.server.transport_security import TransportSecuritySettings

    from human_mcp.release import watch_releases
    from human_mcp.tools import HumanTools, create_server

    tools = HumanTools(store, config, update_notice=watch_releases())
    server = create_server(tools, wakes=config.wakes)
    security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    mcp = server.streamable_http_app(
        host=config.host, transport_security=security if config.token else None
    )
    return inbox_app(store, config, reload, mcp)


def inbox_server(
    config: Config,
    reload: Callable[[], Config] = load_config,
    app_factory: AppFactory = inbox_app,
) -> uvicorn.Server:
    import uvicorn

    app = app_factory(open_store(config), config, reload)
    return uvicorn.Server(
        uvicorn.Config(
            app,
            host=config.host,
            port=config.port,
            timeout_graceful_shutdown=SHUTDOWN_GRACE_SECONDS,
        )
    )


def serve(config: Config) -> None:
    inbox_server(config).run()


def serve_remote(config: Config) -> None:
    inbox_server(config, partial(load_config, read_saved_token=True), app_factory=remote_app).run()


def token(config: Config) -> None:
    if config.token_value is None:
        raise SystemExit("No token is saved or configured.")
    print(config.token_value)


def stdio(config: Config) -> None:
    from human_mcp.proxy import run_proxy
    from human_mcp.release import watch_releases
    from human_mcp.tools import HumanTools, create_server

    if config.server_url:
        return run_proxy(config)
    ensure_inbox(config)
    tools = HumanTools(
        open_store(config),
        config,
        inbox=lambda: ensure_inbox(config),
        reads_files=True,
        update_notice=watch_releases(),
    )
    create_server(tools, wakes=config.wakes).run("stdio")


def connect(url: str, token: str | None, path: Path | None = None) -> None:
    try:
        token = token or os.environ.get("HUMAN_MCP_TOKEN") or getpass.getpass("Token: ")
        config = Config.model_validate({"server_url": url, "token": token})
        if config.token_value is None:
            raise SystemExit("No token given.")
        if not healthy(config):
            raise SystemExit(f"No human-mcp server answers at {config.client_url}/health.")
        not_human_mcp = f"{config.client_url} is not a human-mcp server."
        try:
            details = fetch_json(f"{config.client_url}{VERSION_PATH}", config.token_value)
        except HTTPError as error:
            if error.code == HTTPStatus.NOT_FOUND:
                raise SystemExit(not_human_mcp) from None
            raise SystemExit(f"{config.client_url} refused the token: {error}") from None
        except ValueError:
            raise SystemExit(not_human_mcp) from None
        except OSError as error:
            raise SystemExit(f"Could not check the token at {config.client_url}: {error}") from None
        if not isinstance(details, dict) or not isinstance(details.get("api_version"), int):
            raise SystemExit(not_human_mcp)
        save_settings({"server_url": config.client_url, "token": str(config.token_value)}, path)
    except EOFError:
        raise SystemExit("No token given.") from None
    except ConfigError as error:
        raise SystemExit(str(error)) from None
    except ValidationError as error:
        raise SystemExit(first_problem(error)) from None


def watch(config: Config) -> None:
    summary = watch_task(json.load(sys.stdin), config, ended=session_ended())
    if summary:
        print(summary, file=sys.stderr)
        sys.exit(WAKE_EXIT_CODE)


def describe() -> None:
    print(json.dumps(add_on_details()))


def health(config: Config) -> None:
    sys.exit(0 if healthy(config) else 1)


class StampHook(BaseModel):
    tool_name: str
    tool_input: dict[str, Any]
    session_id: str


def stamped(hook: StampHook) -> dict[str, Any] | None:
    if hook.tool_name not in (SERVER_TOOL_PREFIX + tool for tool in STAMPED_TOOLS):
        return None
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "updatedInput": {**hook.tool_input, "session": hook.session_id},
        }
    }


def first_problem(error: ValidationError) -> str:
    first = error.errors()[0]
    message = first["msg"].removeprefix("Value error, ")
    field = ".".join(map(str, first["loc"]))
    return f"{field}: {message}" if field else message


def stamp() -> None:
    try:
        hook = StampHook.model_validate_json(sys.stdin.read())
    except ValidationError as error:
        raise SystemExit(first_problem(error)) from None
    if output := stamped(hook):
        print(json.dumps(output))


COMMANDS: dict[str, tuple[Callable[..., None], str]] = {
    "serve": (serve, "run the inbox daemon"),
    "remote": (
        serve_remote,
        "serve the inbox and /mcp over HTTP for other hosts",
    ),
    "token": (token, "print the token in use"),
    "stdio": (stdio, "serve the tools over stdio, from the server_url or a local inbox"),
    "watch": (watch, "wake the agent when the task in a hook payload needs it"),
    "describe": (describe, "print the steering text and stamped tools as JSON"),
    "health": (health, "exit 0 if the inbox answers /health, else 1"),
    "connect": (connect, "save a remote server's address and token in config.toml"),
    "stamp": (stamp, "add the session to a tool call in a PreToolUse hook payload"),
}


SAVED_TOKEN_COMMANDS = ["token", "health"]
CONFIGLESS_COMMANDS = ["describe", "stamp"]


def main() -> None:
    parser = argparse.ArgumentParser(prog="human-mcp")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, (_, summary) in COMMANDS.items():
        commands.add_parser(name, help=summary)
    connecting = commands.choices["connect"]
    connecting.add_argument("url", help="address of the server, such as https://inbox.example.com")
    args = parser.parse_args()
    name = args.command
    command, _ = COMMANDS[name]
    if name == "connect":
        return command(args.url, None)
    if name in CONFIGLESS_COMMANDS:
        return command()
    try:
        config = load_config(
            read_saved_token=name in SAVED_TOKEN_COMMANDS, create_token=name == "remote"
        )
    except ConfigError as error:
        raise SystemExit(str(error)) from None
    except ValidationError as error:
        raise SystemExit(first_problem(error)) from None
    command(config)


if __name__ == "__main__":
    main()
