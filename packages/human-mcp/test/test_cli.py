import socket
import stat
import sys
from pathlib import Path

import pytest

from human_mcp.cli import ensure_inbox, open_store
from human_mcp.config import HOST, Config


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


def test_inbox_daemon_starts_when_it_is_not_running() -> None:
    started: list[list[str]] = []

    ensure_inbox(Config(port=unused_port()), start=started.append)

    assert started == [[sys.executable, "-m", "human_mcp.cli", "serve"]]
