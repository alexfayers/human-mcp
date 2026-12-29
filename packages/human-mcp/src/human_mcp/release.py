import threading
import time
from collections.abc import Callable
from contextlib import suppress

from human_mcp.cli import fetch_json
from human_mcp.version import SERVER_UPDATE_COMMAND, VERSION

RELEASE_URL = "https://pypi.org/pypi/human-mcp/json"
CHECK_SECONDS = 24 * 60 * 60

UpdateNotice = Callable[[], str | None]


def release_number(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def notice_for(latest: str) -> str | None:
    with suppress(ValueError):
        if release_number(latest) > release_number(VERSION):
            return (
                f"human-mcp {latest} is out, but {VERSION} is in use. Tell the human to update"
                " the human-mcp plugin or the version their client pins, and any Docker server"
                f" ({SERVER_UPDATE_COMMAND})."
            )
    return None


def watch_releases() -> UpdateNotice:
    """Check for releases in the background, so no tool call waits on the network."""
    notice: str | None = None

    def check() -> None:
        nonlocal notice
        while True:
            # Offline or a bad answer: say nothing and try again later.
            with suppress(Exception):
                notice = notice_for(fetch_json(RELEASE_URL)["info"]["version"])
            time.sleep(CHECK_SECONDS)

    threading.Thread(target=check, daemon=True).start()
    return lambda: notice
