import getpass
import os
import secrets
import shlex
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Annotated, Self
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    SecretStr,
    model_validator,
)

CONFIG_PATH = Path.home() / ".config" / "human-mcp" / "config.toml"
HOST = "127.0.0.1"
LOCAL_HOSTS = [HOST, "localhost"]
ENV_PREFIX = "HUMAN_MCP_"
ANY_ADDRESS = ["0.0.0.0", ""]
LOOPBACK_V6 = "::1"
LOOPBACK_HOSTS = [*LOCAL_HOSTS, LOOPBACK_V6]
LIST_KEYS = ["notify_command"]
TOKEN_FILE = "token"


class ConfigError(Exception):
    pass


class Config(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    human: str = Field(default_factory=getpass.getuser)
    host: str = HOST
    port: int = 8765
    token: SecretStr | None = None
    data_dir: Annotated[Path, AfterValidator(Path.expanduser)] = (
        Path.home() / ".local" / "share" / "human-mcp"
    )
    public_url: HttpUrl | None = None
    notify_command: list[str] | None = None
    notify_batch_seconds: float = 60
    default_ttl_hours: float = 24
    wait_seconds: float = 45
    attachment_inline_max_bytes: int = 1024 * 1024
    max_upload_bytes: int = 25 * 1024 * 1024
    wakes: bool = False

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
    path: Path = CONFIG_PATH, read_saved_token: bool = False, create_token: bool = False
) -> Config:
    try:
        settings = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path}: {error}") from error
    for key in Config.model_fields:
        if value := os.environ.get(f"{ENV_PREFIX}{key.upper()}"):
            settings[key] = shlex.split(value) if key in LIST_KEYS else value
    if (read_saved_token or create_token) and not settings.get("token"):
        data_dir = Path(settings.get("data_dir", Config.model_fields["data_dir"].default))
        if token := saved_token(data_dir.expanduser(), create_token):
            settings["token"] = token
    return Config.model_validate(settings)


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
        f"Saved token {token} in {saved}. Show it with: human-mcp token",
        file=sys.stderr,
    )
    return token


def private_data_dir(data_dir: Path) -> Path:
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    data_dir.chmod(0o700)
    return data_dir
