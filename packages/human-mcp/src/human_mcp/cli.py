import argparse
import subprocess
import sys
import urllib.request
from collections.abc import Callable

import uvicorn

from human_mcp.config import HOST, Config, load_config, private_data_dir
from human_mcp.inbox.app import create_app
from human_mcp.store import Store
from human_mcp.tools import HumanTools, Notify, create_server

SERVE = [sys.executable, "-m", "human_mcp.cli", "serve"]
HEALTH_TIMEOUT_SECONDS = 1
SHUTDOWN_GRACE_SECONDS = 1


def open_store(config: Config) -> Store:
    return Store(private_data_dir(config.data_dir), config.human)


def run_detached(command: list[str]) -> None:
    subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def command_notifier(
    config: Callable[[], Config] = load_config, run: Callable[[list[str]], object] = run_detached
) -> Notify:
    def notify(title: str, url: str) -> None:
        if command := config().notify_command:
            run([part.replace("{title}", title).replace("{url}", url) for part in command])

    return notify


def ensure_inbox(config: Config, start: Callable[[list[str]], object] = run_detached) -> None:
    try:
        with urllib.request.urlopen(f"{config.base_url}/health", timeout=HEALTH_TIMEOUT_SECONDS):
            pass
    except OSError:
        start(SERVE)


def inbox_server(config: Config) -> uvicorn.Server:
    return uvicorn.Server(
        uvicorn.Config(
            create_app(open_store(config)),
            host=HOST,
            port=config.port,
            timeout_graceful_shutdown=SHUTDOWN_GRACE_SECONDS,
        )
    )


def serve(config: Config) -> None:
    inbox_server(config).run()


def stdio(config: Config) -> None:
    ensure_inbox(config)
    tools = HumanTools(open_store(config), config, command_notifier())
    create_server(tools).run("stdio")


COMMANDS = {
    "serve": (serve, "run the inbox daemon"),
    "stdio": (stdio, "serve the tools over stdio, starting the inbox if needed"),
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
