import stat
import tomllib
from pathlib import Path

import pytest
from conftest import TOKEN

from human_mcp.cli import connect


def test_connect_saves_the_server_and_token_privately_beside_other_settings(
    server_url: str, tmp_path: Path
) -> None:
    path = tmp_path / "config.toml"
    path.write_text('human = "ada"\n')
    connect(server_url, TOKEN, path)
    assert tomllib.loads(path.read_text()) == {
        "human": "ada",
        "server_url": server_url,
        "token": TOKEN,
    }
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_connect_saves_nothing_when_the_server_refuses_the_token(
    server_url: str, tmp_path: Path
) -> None:
    path = tmp_path / "config.toml"
    with pytest.raises(SystemExit, match="refused the token"):
        connect(server_url, "wrong", path)
    assert not path.exists()


def test_connect_saves_nothing_when_no_token_is_given(
    server_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("getpass.getpass", lambda prompt: "")
    path = tmp_path / "config.toml"
    with pytest.raises(SystemExit, match="No token"):
        connect(server_url, None, path)
    assert not path.exists()


def test_connect_saves_nothing_when_the_token_check_cannot_reach_the_server(
    server_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def time_out(url: str, token: str | None = None) -> None:
        raise TimeoutError

    monkeypatch.setattr("human_mcp.cli.fetch_json", time_out)
    path = tmp_path / "config.toml"
    with pytest.raises(SystemExit, match="Could not check the token"):
        connect(server_url, TOKEN, path)
    assert not path.exists()


def test_connect_refuses_plain_http_beyond_loopback(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    with pytest.raises(SystemExit, match="https"):
        connect("http://inbox.example.com", TOKEN, path)
    assert not path.exists()
