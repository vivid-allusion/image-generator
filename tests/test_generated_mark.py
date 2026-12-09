"""Tests for marking a prompt file as generated."""

from pathlib import Path

import pytest

from image_generator.processing.generated_mark import mark_generated


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (
            "---\nversion: 3\ngenerated: false\nstudio:\n  a: 1\n---\nA fox.\n",
            "---\nversion: 3\ngenerated: true\nstudio:\n  a: 1\n---\nA fox.\n",
        ),
        (
            "---\ntitle: x\nversion: 2\nstudio:\n  generated: kept\n---\nA heron.\n",
            "---\ntitle: x\nversion: 2\ngenerated: true\n"
            "studio:\n  generated: kept\n---\nA heron.\n",
        ),
        ("---\ntitle: x\n---\nAn owl.", "---\ngenerated: true\ntitle: x\n---\nAn owl."),
        ("A boat.\n", "---\ngenerated: true\n---\n\nA boat.\n"),
        ("---\nunclosed\n", "---\ngenerated: true\n---\n\n---\nunclosed\n"),
        (
            "---\r\nversion: 1\r\ngenerated: false\r\n---\r\nA cat.\r\n",
            "---\r\nversion: 1\r\ngenerated: true\r\n---\r\nA cat.\r\n",
        ),
        ("---\r\nversion: 1\r\n---\r\n", "---\r\nversion: 1\r\ngenerated: true\r\n---\r\n"),
        ("A dog.\r\n", "---\r\ngenerated: true\r\n---\r\n\r\nA dog.\r\n"),
        ("---\ngenerated:\n---\n", "---\ngenerated: true\n---\n"),
        ("---\ngenerated: false  # new\n---\n", "---\ngenerated: true  # new\n---\n"),
        ("---\ngenerated: true\n---\nA pig.\n", "---\ngenerated: true\n---\nA pig.\n"),
    ],
)
def test_mark_generated(tmp_path: Path, before: str, after: str) -> None:
    path = tmp_path / "shot.md"
    path.write_bytes(before.encode("utf-8"))
    mark_generated(path)
    assert path.read_bytes() == after.encode("utf-8")


def test_write_failure_is_not_raised(tmp_path: Path) -> None:
    mark_generated(tmp_path / "gone.md")
