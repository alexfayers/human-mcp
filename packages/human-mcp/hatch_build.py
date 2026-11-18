from pathlib import Path
from typing import Any

from hatchling.metadata.plugin.interface import MetadataHookInterface


class ReadmeHook(MetadataHookInterface):
    def update(self, metadata: dict[str, Any]) -> None:
        root = Path(self.root)
        readme = next(
            path for path in (root / "README.md", root.parent.parent / "README.md") if path.exists()
        )
        metadata["readme"] = {"content-type": "text/markdown", "text": readme.read_text()}
