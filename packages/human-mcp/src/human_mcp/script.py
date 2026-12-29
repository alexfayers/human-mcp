from pathlib import Path

from mcp.server.mcpserver.exceptions import ToolError


def read_script(path: str) -> str:
    script = Path(path).expanduser()
    if not script.is_absolute():
        raise ToolError(f"script_file needs an absolute path, not {path!r}.")
    try:
        # A pipe or device could block or never end.
        if script.exists() and not script.is_file():
            raise ToolError(f"script_file {path!r} is not a file.")
        text = script.read_text(encoding="utf-8")
        if "\0" in text:
            raise ValueError
    except ValueError:
        raise ToolError(f"script_file {path!r} is not a UTF-8 text file.") from None
    except OSError as error:
        raise ToolError(f"Could not read script_file {path!r}: {error.strerror}.") from None
    return text
