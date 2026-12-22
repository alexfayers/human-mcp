import os
import stat
import tomllib
from pathlib import Path

import pytest
import tomli_w
from pydantic import SecretStr, ValidationError

from human_mcp.config import Config, ConfigError, load_config, save_settings

TOKEN = "s3cret"


def test_environment_tells_the_server_an_add_on_wakes_the_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HUMAN_MCP_WAKES", "1")

    assert load_config(tmp_path / "missing.toml").wakes is True


def test_environment_sets_the_webhook_body_from_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HUMAN_MCP_NOTIFY_WEBHOOK_BODY", '{"a": {"b": "{title}"}}')

    assert load_config(tmp_path / "missing.toml").notify_webhook_body == {"a": {"b": "{title}"}}


def test_malformed_webhook_body_json_is_a_config_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HUMAN_MCP_NOTIFY_WEBHOOK_BODY", "{nope")

    with pytest.raises(ConfigError, match="NOTIFY_WEBHOOK_BODY"):
        load_config(tmp_path / "missing.toml")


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


def test_config_and_data_follow_the_xdg_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_home, data_home = tmp_path / "config", tmp_path / "data"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    (config_home / "human-mcp").mkdir(parents=True)
    (config_home / "human-mcp" / "config.toml").write_text('human = "ada"\n')
    config = load_config()
    assert (config.human, config.data_dir) == ("ada", data_home / "human-mcp")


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


def test_remote_makes_a_private_token_once_and_reuses_it(
    container: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = load_config(container / "missing.toml", create_token=True)

    token = config.token_value
    assert token and len(token) == 64
    saved = container / "data" / "token"
    assert saved.read_text() == token
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    assert token not in capsys.readouterr().err

    assert load_config(container / "missing.toml", create_token=True).token_value == token
    assert token not in capsys.readouterr().err


def saved_file(container: Path, text: str = "saved", mode: int = 0o600) -> Path:
    saved = container / "data" / "token"
    saved.parent.mkdir(exist_ok=True)
    saved.write_text(text)
    saved.chmod(mode)
    return saved


def test_local_commands_ignore_the_saved_token(
    container: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("HUMAN_MCP_HOST")
    saved_file(container)
    settings = container / "config.toml"
    settings.write_text('host = "127.0.0.1"\n')
    assert load_config(settings).token_value is None


@pytest.mark.parametrize("source", ["env", "file"])
def test_configured_token_wins_over_the_saved_file(
    container: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    saved_file(container)
    settings = container / "config.toml"
    if source == "env":
        monkeypatch.setenv("HUMAN_MCP_TOKEN", TOKEN)
    else:
        settings.write_text(f'token = "{TOKEN}"\n')
    assert load_config(settings, create_token=True).token_value == TOKEN


@pytest.mark.parametrize("empty", ["env", "file"])
def test_an_empty_token_counts_as_none(
    container: Path, monkeypatch: pytest.MonkeyPatch, empty: str
) -> None:
    saved_file(container)
    settings = container / "config.toml"
    if empty == "env":
        monkeypatch.setenv("HUMAN_MCP_TOKEN", "")
    else:
        settings.write_text('token = ""\n')
    assert load_config(settings, read_saved_token=True).token_value == "saved"


def test_remote_replaces_an_empty_token_file(container: Path) -> None:
    saved = saved_file(container, text="")
    token = load_config(container / "missing.toml", create_token=True).token_value
    assert token and len(token) == 64
    assert saved.read_text() == token


def test_reading_the_saved_token_makes_the_file_private(container: Path) -> None:
    saved = saved_file(container, mode=0o644)
    load_config(container / "missing.toml", read_saved_token=True)
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600


def test_remote_uses_the_token_a_racing_process_saved(
    container: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_link = os.link

    def lose_the_race(source: Path, target: Path) -> None:
        saved_file(container, text="winner")
        real_link(source, target)

    monkeypatch.setattr(os, "link", lose_the_race)
    assert load_config(container / "missing.toml", create_token=True).token_value == "winner"


def test_remote_uses_the_token_a_racing_process_saved_after_the_empty_file_goes(
    container: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved_file(container, text="")
    real_link = os.link
    calls = []

    def lose_the_second_race(source: Path, target: Path) -> None:
        calls.append(source)
        if len(calls) == 2:
            saved_file(container, text="winner")
        real_link(source, target)

    monkeypatch.setattr(os, "link", lose_the_second_race)
    assert load_config(container / "missing.toml", create_token=True).token_value == "winner"


def test_saving_settings_makes_an_existing_config_private(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('server_url = "http://old"\n')
    path.chmod(0o644)
    save_settings({"token": TOKEN}, path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert tomllib.loads(path.read_text()) == {"server_url": "http://old", "token": TOKEN}


def test_a_failed_save_leaves_the_old_config_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.toml"
    path.write_text('server_url = "http://old"\n')

    def broken_dump(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(tomli_w, "dump", broken_dump)
    with pytest.raises(OSError, match="disk full"):
        save_settings({"token": TOKEN}, path)
    assert path.read_text() == 'server_url = "http://old"\n'
    assert [entry.name for entry in tmp_path.iterdir()] == ["config.toml"]


@pytest.mark.parametrize("field", ["server_url", "public_url"])
@pytest.mark.parametrize(
    "url",
    ["http://127.0.0.1:8765", "http://localhost:8765", "http://[::1]:8765", "https://a.example"],
)
def test_config_accepts_https_and_plain_http_on_loopback(field: str, url: str) -> None:
    assert getattr(Config.model_validate({field: url}), field) is not None


@pytest.mark.parametrize("field", ["server_url", "public_url"])
def test_config_refuses_plain_http_beyond_loopback(field: str) -> None:
    with pytest.raises(ValidationError, match="https"):
        Config.model_validate({field: "http://inbox.example.com"})


@pytest.mark.parametrize("url", ["http://hooks.example.com/x", "http://10.0.0.5/x"])
def test_config_refuses_a_plain_http_webhook_beyond_loopback(url: str) -> None:
    with pytest.raises(ValidationError, match="https"):
        Config.model_validate({"notify_webhook": url})


@pytest.mark.parametrize("url", ["http://localhost:9/x", "https://hooks.example.com/x"])
def test_config_accepts_https_and_loopback_webhooks(url: str) -> None:
    assert Config.model_validate({"notify_webhook": url}).notify_webhook is not None


def test_saving_settings_creates_a_private_config_dir_and_file(tmp_path: Path) -> None:
    path = tmp_path / "new" / "config.toml"
    save_settings({"token": TOKEN}, path)
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert path.stat().st_mode & 0o777 == 0o600
