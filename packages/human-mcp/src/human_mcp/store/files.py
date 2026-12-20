import itertools
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple


class Upload(NamedTuple):
    name: str
    data: bytes
    field: str | None = None


def save_file(folder: Path, name: str, data: bytes) -> Path:
    safe = Path(Path(name.replace("\0", "")).name.lstrip(".") or "attachment")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / safe
    copies = itertools.count(2)
    while True:
        try:
            with path.open("xb") as file:
                file.write(data)
            return path
        except FileExistsError:
            path = folder / f"{safe.stem}-{next(copies)}{safe.suffix}"


def save_uploads(folder: Path, uploads: Iterable[Upload]) -> dict[str, list[str]]:
    field_files: dict[str, list[str]] = {}
    for upload in uploads:
        path = save_file(folder, upload.name, upload.data)
        if upload.field:
            field_files.setdefault(upload.field, []).append(str(path))
    return field_files


class Attachments:
    def __init__(self, root: Path, folders: set[str] | None = None) -> None:
        self._root = root
        self._folders = folders

    @classmethod
    def scan(cls, root: Path) -> "Attachments":
        return cls(root, {folder.name for folder in root.iterdir()} if root.is_dir() else set())

    def __call__(self, task_id: str) -> list[str]:
        if self._folders is not None and task_id not in self._folders:
            return []
        return sorted(map(str, (self._root / task_id).glob("*")))
