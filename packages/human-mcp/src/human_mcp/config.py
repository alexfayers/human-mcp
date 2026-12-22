import getpass
import json
import os
import secrets
import shlex
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Annotated, Any, Self
from urllib.parse import urlsplit

import tomli_w
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    SecretStr,
    model_validator,
)

APP_NAME = "human-mcp"
HOST = "127.0.0.1"
LOCAL_HOSTS = [HOST, "localhost"]
ENV_PREFIX = "HUMAN_MCP_"
ANY_ADDRESS = ["0.0.0.0", ""]
LOOPBACK_V6 = "::1"
LOOPBACK_HOSTS = [*LOCAL_HOSTS, LOOPBACK_V6]
LIST_KEYS = ["notify_command"]
JSON_KEYS = ["notify_webhook_body"]
TOKEN_FILE = "token"
AGENT_TASK_PATH = "/api/agent/tasks/{task_id}"
MAX_AGENT_WAIT_SECONDS = 60


def require_https_beyond_loopback(url: HttpUrl) -> HttpUrl:
    if url.scheme == "http" and (url.host or "").strip("[]") not in LOOPBACK_HOSTS:
        raise ValueError("use https:// unless the host is 127.0.0.1, ::1 or localhost")
    return url


SecureUrl = Annotated[HttpUrl, AfterValidator(require_https_beyond_loopback)]


class ConfigError(Exception):
    pass


def xdg_dir(variable: str, fallback: str) -> Path:
    return Path(os.environ.get(variable) or Path.home() / fallback) / APP_NAME


def config_path() -> Path:
    return xdg_dir("XDG_CONFIG_HOME", ".config") / "config.toml"


def data_path() -> Path:
    return xdg_dir("XDG_DATA_HOME", ".local/share")


class Config(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    human: str = Field(default_factory=getpass.getuser)
    host: str = HOST
    port: int = 8765
    token: SecretStr | None = None
    data_dir: Annotated[Path, AfterValidator(Path.expanduser)] = Field(default_factory=data_path)
    public_url: SecureUrl | None = None
    server_url: SecureUrl | None = None
    notify_command: list[str] | None = None
    notify_webhook: SecureUrl | None = None
    notify_webhook_body: dict[str, Any] = {"title": "{title}", "url": "{url}"}
    notify_batch_seconds: float = 60
    default_ttl_hours: float = 24
    wait_seconds: float = 45
    attachment_inline_max_bytes: int = 1024 * 1024
    max_upload_bytes: int = 25 * 1024 * 1024
    wakes: bool = False
    dev: bool = False

    @model_validator(mode="after")
    def listens_only_locally_without_a_token(self) -> Self:
        if self.token_value is None and self.host not in LOOPBACK_HOSTS:
            raise ValueError(
                f"Set {ENV_PREFIX}TOKEN (or token in config.toml) "
                f"to listen on {self.host or 'all addresses'}."
            )
        return self

    @property
    def token_value(self) -> str | None:
        return self.token.get_secret_value() if self.token else None

    def _client_host(self) -> str:
        if self.host in ANY_ADDRESS:
            return HOST
        if self.host == "::":
            return LOOPBACK_V6
        return self.host

    @property
    def base_url(self) -> str:
        host = self._client_host()
        if ":" in host:
            host = f"[{host}]"
        return f"http://{host}:{self.port}"

    @property
    def client_url(self) -> str:
        return str(self.server_url).rstrip("/") if self.server_url else self.base_url

    @property
    def inbox_url(self) -> str:
        return f"{str(self.public_url or self.base_url).rstrip('/')}/"

    @property
    def inbox_hosts(self) -> list[str]:
        public = [self.public_url.host] if self.public_url and self.public_url.host else []
        return LOCAL_HOSTS + public

    @property
    def inbox_origins(self) -> list[str]:
        if not self.public_url:
            return []
        address = urlsplit(str(self.public_url))
        return [f"{address.scheme}://{address.netloc}"]

    def task_url(self, task_id: str) -> str:
        return f"{self.inbox_url}#{task_id}"


def load_config(
    path: Path | None = None, read_saved_token: bool = False, create_token: bool = False
) -> Config:
    path = path or config_path()
    try:
        settings = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path}: {error}") from error
    for key in Config.model_fields:
        if value := os.environ.get(f"{ENV_PREFIX}{key.upper()}"):
            settings[key] = shlex.split(value) if key in LIST_KEYS else value
            if key in JSON_KEYS:
                try:
                    settings[key] = json.loads(value)
                except json.JSONDecodeError as error:
                    raise ConfigError(f"{ENV_PREFIX}{key.upper()}: {error}") from error
    if (read_saved_token or create_token) and not settings.get("token"):
        data_dir = Path(settings.get("data_dir", data_path()))
        if token := saved_token(data_dir.expanduser(), create_token):
            settings["token"] = token
    return Config.model_validate(settings)


def save_settings(settings: dict[str, str], path: Path | None = None) -> None:
    path = path or config_path()
    try:
        current = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path}: {error}") from error
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, partial = tempfile.mkstemp(dir=path.parent, prefix=".config-")
    try:
        with os.fdopen(descriptor, "wb") as file:
            tomli_w.dump(current | settings, file)
        os.replace(partial, path)
    except BaseException:
        Path(partial).unlink(missing_ok=True)
        raise


def saved_token(data_dir: Path, create: bool) -> str | None:
    saved = data_dir / TOKEN_FILE
    if saved.exists():
        saved.chmod(0o600)
        if token := saved.read_text(encoding="utf-8").strip():
            return token
    if not create:
        return None
    private_data_dir(data_dir)
    return make_token(data_dir, saved)


def make_token(data_dir: Path, saved: Path) -> str:
    token = secrets.token_hex(32)
    descriptor, partial = tempfile.mkstemp(dir=data_dir, prefix=".token-")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(token)
        try:
            os.link(partial, saved)
        except FileExistsError:
            if existing := saved.read_text(encoding="utf-8").strip():
                return existing
            saved.unlink()
            try:
                os.link(partial, saved)
            except FileExistsError:
                return saved.read_text(encoding="utf-8").strip()
    finally:
        os.unlink(partial)
    print(
        f"Saved a new token in {saved}. Show it with: human-mcp token",
        file=sys.stderr,
    )
    return token


def private_data_dir(data_dir: Path) -> Path:
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    data_dir.chmod(0o700)
    return data_dir
