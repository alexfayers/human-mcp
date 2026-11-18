import getpass
import tomllib
from pathlib import Path
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

CONFIG_PATH = Path.home() / ".config" / "human-mcp" / "config.toml"
HOST = "127.0.0.1"


class Config(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    human: str = Field(default_factory=getpass.getuser)
    port: int = 8765
    data_dir: Annotated[Path, AfterValidator(Path.expanduser)] = (
        Path.home() / ".local" / "share" / "human-mcp"
    )
    notify_command: list[str] | None = None
    default_ttl_hours: float = 24
    wait_seconds: float = 45
    attachment_inline_max_bytes: int = 1024 * 1024

    @property
    def base_url(self) -> str:
        return f"http://{HOST}:{self.port}"

    @property
    def inbox_url(self) -> str:
        return f"{self.base_url}/"


def load_config(path: Path = CONFIG_PATH) -> Config:
    if not path.exists():
        return Config()
    return Config.model_validate(tomllib.loads(path.read_text(encoding="utf-8")))


def private_data_dir(data_dir: Path) -> Path:
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    data_dir.chmod(0o700)
    return data_dir
