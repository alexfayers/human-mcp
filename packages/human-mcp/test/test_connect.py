import http.server
import stat
import sys
import threading
import tomllib
from pathlib import Path

import pytest
from conftest import TOKEN

from human_mcp.cli import connect, main
from human_mcp.config import HOST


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


def test_connect_reads_the_token_from_the_environment_without_prompting(
    server_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_prompt(prompt: str) -> str:
        raise AssertionError("prompted")

    monkeypatch.setattr("getpass.getpass", no_prompt)
    monkeypatch.setenv("HUMAN_MCP_TOKEN", TOKEN)
    path = tmp_path / "config.toml"
    connect(server_url, None, path)
    assert tomllib.loads(path.read_text())["token"] == TOKEN


def test_connect_exits_cleanly_when_there_is_no_terminal_to_prompt(
    server_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def eof(prompt: str) -> str:
        raise EOFError

    monkeypatch.setattr("getpass.getpass", eof)
    monkeypatch.delenv("HUMAN_MCP_TOKEN", raising=False)
    path = tmp_path / "config.toml"
    with pytest.raises(SystemExit, match="No token given."):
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


@pytest.mark.parametrize("body", [b"", b"<html></html>", b'{"api_version": "x"}'])
def test_connect_saves_nothing_when_the_server_is_not_human_mcp(
    body: bytes, tmp_path: Path
) -> None:
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200 if self.path == "/health" else 404)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass

    server = http.server.HTTPServer((HOST, 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    path = tmp_path / "config.toml"
    try:
        with pytest.raises(SystemExit, match="not a human-mcp server"):
            connect(f"http://{HOST}:{server.server_port}", TOKEN, path)
    finally:
        server.shutdown()
        server.server_close()
    assert not path.exists()


def test_connect_takes_no_token_on_the_command_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["human-mcp", "connect", "http://x", "--token", "secret"])
    with pytest.raises(SystemExit) as exit_info:
        main()
    assert exit_info.value.code == 2
    assert "--token" in capsys.readouterr().err
