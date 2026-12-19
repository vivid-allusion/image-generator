"""Generator-side error placeholder images for failed generations.

Failed results get a red card with the error text, named ``_FAILED`` after
the take the engine reserved (expected_path), else after the prompt file,
with an ``_ERROR.log`` beside it. Prompts that share one error text get
instead a single ``<ts>_ERROR.png`` for the run, beside the run-level
``<ts>_ERROR.log``. The take's own name stays free.
"""

import textwrap
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from loguru import logger
from PIL import Image, ImageDraw, ImageFont

from ..constants import TIMESTAMP_FORMAT
from ..datatypes import MarkdownFile
from ..utils.path_resolver import relative_posix
from .context import PipelineContext
from .markdown_parser import index_md_files
from .payload import (
    compose_payload,
    error_info,
    failed_card_path,
    fit_payload,
    inject_payload,
)
from .results import success_paths

_ASPECT_1K = {
    "21:9": (1584, 672),
    "16:9": (1280, 720),
    "1:1": (1024, 1024),
    "9:16": (672, 1584),
}

BACKGROUND = (200, 0, 0)
FOREGROUND = (0, 0, 0)


def write_placeholders(
    ctx: PipelineContext,
    results: list[Any],
    payloads: dict[str, str] | None = None,
) -> list[Path]:
    """Write error cards for failed results; returns card paths.

    A result whose error text no other shares gets its own card + ``_ERROR.log``;
    the rest share one ``<ts>_ERROR.png`` at the top of the output folder.
    """
    successes = success_paths(results)
    errors = [r for r in results if r.status == "error"]
    if not errors:
        return []
    media_type = str(ctx.profile.get("media_type") or "image")
    if media_type != "image":
        logger.warning(
            f"Skipping {len(errors)} placeholder(s): media_type={media_type} "
            "is not supported (image-only)"
        )
        return []
    size = derive_size(ctx.profile, successes) or (1024, 1024)

    groups: dict[str, list[Any]] = {}
    for result in errors:
        groups.setdefault(result.error_msg, []).append(result)
    shared = {msg: group for msg, group in groups.items() if len(group) > 1}
    by_source = index_md_files(ctx.md_files)
    written: list[Path] = []
    for msg, group in groups.items():
        if msg not in shared:
            path = _write_error_placeholder(ctx, group[0], by_source, payloads, size)
            if path is not None:
                written.append(path)
    if shared:
        path = _write_run_card(ctx, shared, size)
        if path is not None:
            written.append(path)
    return written


def _write_run_card(
    ctx: PipelineContext,
    shared: dict[str, list[Any]],
    size: tuple[int, int],
) -> Path | None:
    """Render the one run card naming each shared reason and how many prompts it failed."""
    card = ctx.output_dir / f"{datetime.now().strftime(TIMESTAMP_FORMAT)}_ERROR.png"
    text = " ".join(f"{len(group)} prompts failed: {msg}" for msg, group in shared.items())
    try:
        card.parent.mkdir(parents=True, exist_ok=True)
        render_placeholder(card, text, size)
        logger.info(f"Run error card written: {card}")
        return card
    except Exception as exc:
        logger.error(f"Failed to write the run error card: {exc}")
        return None


def write_crash_placeholders(ctx: PipelineContext, exc: Exception) -> list[Path]:
    """Cards + logs for every input of a run whose engine raised."""
    results = [
        SimpleNamespace(
            status="error",
            source_path=md["path"],
            path=None,
            error_msg=f"{type(exc).__name__}: {exc}",
            expected_path=None,
            metadata={},
        )
        for md in ctx.md_files
    ]
    return write_placeholders(ctx, results)


def _fallback_path(ctx: PipelineContext, source: Path) -> Path:
    """A take named after the prompt file, whose failure card does not exist yet."""
    ext = str(ctx.profile.get("parameters", {}).get("output_format") or "png").lstrip(".")
    rel = relative_posix(source.parent, ctx.input_root) or ""
    folder = ctx.output_dir / rel
    path = folder / f"{source.stem}.{ext}"
    n = 1
    while failed_card_path(path).exists():
        path = folder / f"{source.stem}-{n}.{ext}"
        n += 1
    return path


def _write_error_placeholder(
    ctx: PipelineContext,
    result: Any,
    by_source: dict[str, MarkdownFile],
    payloads: dict[str, str] | None,
    size: tuple[int, int],
) -> Path | None:
    """Render one error card and its log; named after the reserved take, else the prompt."""
    take = getattr(result, "expected_path", None) or _fallback_path(ctx, result.source_path)
    card = failed_card_path(take)
    md_file = by_source.get(str(result.source_path))
    try:
        card.parent.mkdir(parents=True, exist_ok=True)
        render_placeholder(card, result.error_msg, size)
        log = take.with_name(take.stem + "_ERROR.log")
        if not log.exists():
            log.write_text(
                f"prompt file: {result.source_path.name}\nerror: {result.error_msg}\n",
                encoding="utf-8",
            )
        if ctx.save_payloads and md_file is not None:
            text = payloads.get(str(card)) if payloads is not None else None
            if text is None:
                payload = compose_payload(
                    ctx,
                    md_file,
                    card,
                    error=error_info(result.error_msg),
                )
                text = fit_payload(payload)
            inject_payload(card, text=text)
        logger.info(f"Placeholder written: {card}")
        return card
    except Exception as exc:
        logger.error(f"Failed to write placeholder for {result.source_path.name}: {exc}")
        return None


def derive_size(profile: dict[str, Any], success_paths: list[Path]) -> tuple[int, int] | None:
    """Placeholder size: profile aspect/resolution, else first success image."""
    params = dict(profile.get("parameters", {}))
    aspect = str(params.get("aspect_ratio", "") or "").strip()
    resolution = str(params.get("resolution", "1K") or "").strip().upper()
    base = _ASPECT_1K.get(aspect)
    if base:
        factor = 2 if resolution == "2K" else 1
        return (base[0] * factor, base[1] * factor)
    for path in success_paths:
        try:
            with Image.open(path) as img:
                return (img.width, img.height)
        except Exception:
            continue
    return None


def render_placeholder(path: Path, error_msg: str, size: tuple[int, int]) -> None:
    """Draw red background with wrapped black error text; overflow crops."""
    width, height = size
    image = Image.new("RGB", (width, height), BACKGROUND)
    draw = ImageDraw.Draw(image)
    font_size = max(12, width // 60)
    font = ImageFont.load_default(size=font_size)
    margin = max(8, width // 100)
    chars = max(10, (width - 2 * margin) // (font_size // 2))
    lines = textwrap.wrap(error_msg or "Generation failed", chars)
    y = margin
    for line in lines:
        if y + font_size > height - margin:
            break
        draw.text((margin, y), line, fill=FOREGROUND, font=font)
        y += font_size + font_size // 3
    image.save(path)
