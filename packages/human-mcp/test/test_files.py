from pathlib import Path

import pytest
from conftest import PNG
from mcp.types import ImageContent, TextContent

from human_mcp.store.files import save_file
from human_mcp.tools import inline


@pytest.mark.parametrize(
    ("name", "saved"),
    [
        (".env", "env"),
        ("...hidden.txt", "hidden.txt"),
        ("a\0b.txt", "ab.txt"),
        (".\0hidden", "hidden"),
        ("\0", "attachment"),
        ("", "attachment"),
        ("...", "attachment"),
        ("../../up.txt", "up.txt"),
    ],
)
def test_save_file_makes_the_name_safe(tmp_path: Path, name: str, saved: str) -> None:
    path = save_file(tmp_path / "task", name, b"x")
    assert path == tmp_path / "task" / saved
    assert path.read_bytes() == b"x"


def test_inline_takes_a_file_exactly_at_the_size_limit(tmp_path: Path) -> None:
    file = tmp_path / "a.txt"
    file.write_text("12345")
    assert inline(file, 5) == TextContent(type="text", text="a.txt:\n12345")
    assert inline(file, 4) is None


def test_inline_skips_a_missing_file(tmp_path: Path) -> None:
    assert inline(tmp_path / "gone.txt", 100) is None


def test_inline_skips_a_text_file_with_a_nul(tmp_path: Path) -> None:
    file = tmp_path / "a.txt"
    file.write_bytes(b"ab\0cd")
    assert inline(file, 100) is None


def test_inline_skips_a_file_that_is_not_utf8(tmp_path: Path) -> None:
    file = tmp_path / "a.txt"
    file.write_bytes("é".encode("latin-1"))
    assert inline(file, 100) is None


def test_inline_reads_text_as_utf8(tmp_path: Path) -> None:
    file = tmp_path / "a.txt"
    file.write_bytes("é".encode())
    assert inline(file, 100) == TextContent(type="text", text="a.txt:\né")


def test_inline_sends_an_image_by_its_mime_type(tmp_path: Path) -> None:
    file = tmp_path / "a.png"
    file.write_bytes(PNG)
    assert isinstance(inline(file, 10_000), ImageContent)
    other = tmp_path / "a.png.txt"
    other.write_bytes(PNG)
    assert inline(other, 10_000) is None
