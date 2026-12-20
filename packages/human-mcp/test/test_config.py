from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from human_mcp.config import Config, load_config

TOKEN = "s3cret"


def test_environment_sets_the_config_in_a_container(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HUMAN_MCP_HOST", "0.0.0.0")
    monkeypatch.setenv("HUMAN_MCP_PORT", "9000")
    monkeypatch.setenv("HUMAN_MCP_TOKEN", TOKEN)
    monkeypatch.setenv("HUMAN_MCP_DATA_DIR", str(tmp_path / "data"))
    config = load_config(tmp_path / "missing.toml")
    assert (config.host, config.port, config.data_dir) == ("0.0.0.0", 9000, tmp_path / "data")
    assert config.token and config.token.get_secret_value() == TOKEN


def test_environment_sets_the_notify_command_as_a_shell_style_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HUMAN_MCP_NOTIFY_COMMAND", 'notify-send "{title} now" {url}')
    config = load_config(tmp_path / "missing.toml")
    assert config.notify_command == ["notify-send", "{title} now", "{url}"]


@pytest.mark.parametrize(
    ("host", "url"),
    [
        ("127.0.0.1", "http://127.0.0.1:9"),
        ("0.0.0.0", "http://127.0.0.1:9"),
        ("::", "http://[::1]:9"),
        ("10.0.0.5", "http://10.0.0.5:9"),
        ("fd00::1", "http://[fd00::1]:9"),
    ],
)
def test_local_clients_reach_the_server_on_the_address_it_listens_on(host: str, url: str) -> None:
    assert Config(host=host, port=9, token=SecretStr("t")).base_url == url


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "", "10.0.0.5"])
def test_config_refuses_to_listen_beyond_loopback_without_a_token(host: str) -> None:
    with pytest.raises(ValidationError, match="Set HUMAN_MCP_TOKEN .* to listen on"):
        Config(host=host)


def test_config_treats_an_empty_token_as_no_token() -> None:
    with pytest.raises(ValidationError, match="Set HUMAN_MCP_TOKEN"):
        Config(host="0.0.0.0", token=SecretStr(""))


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_config_listens_on_loopback_without_a_token(host: str) -> None:
    assert Config(host=host).token_value is None


def test_token_value_is_the_plain_token() -> None:
    assert Config(token=SecretStr(TOKEN)).token_value == TOKEN
