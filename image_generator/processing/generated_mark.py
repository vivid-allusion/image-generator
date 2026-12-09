"""Set ``generated: true`` in a prompt file's front matter — a text edit only."""

import re
from pathlib import Path

from loguru import logger

_FENCE = re.compile(r"---\s*")
_GENERATED = re.compile(r"(generated:[ \t]*)([^\r\n]*?)([ \t]*(?:[ \t]#[^\r\n]*)?[\r\n]*)")


def _marked(text: str) -> str:
    """Return text saying ``generated: true``; every other character stays."""
    lines = text.split("\n")
    end = None
    if _FENCE.fullmatch(lines[0].strip()):
        end = next((i for i in range(1, len(lines)) if _FENCE.fullmatch(lines[i].strip())), None)
    eol = "\r" if lines[0].endswith("\r") else ""
    if end is None:
        return "\n".join([f"---{eol}", f"generated: true{eol}", f"---{eol}", eol, *lines])
    for index in range(1, end):
        match = _GENERATED.fullmatch(lines[index])
        if match:
            if match[2] != "true":
                # The space is for a bare `generated:` key.
                key = match[1] if match[1].endswith((" ", "\t")) else f"{match[1]} "
                lines[index] = f"{key}true{match[3]}"
            return "\n".join(lines)
    after = next((i for i in range(1, end) if lines[i].startswith("version:")), 0)
    lines.insert(after + 1, f"generated: true{eol}")
    return "\n".join(lines)


def mark_generated(path: Path) -> None:
    """Mark one prompt file in place. A failure is logged, never raised."""
    try:
        # Bytes in and out, so line endings are never translated.
        text = path.read_bytes().decode("utf-8")
        new = _marked(text)
        if new != text:
            path.write_bytes(new.encode("utf-8"))
    except (OSError, UnicodeError) as exc:
        logger.error(f"Could not mark {path.name} as generated: {exc}")
