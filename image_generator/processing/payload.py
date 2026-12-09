"""Generation payload embedding — marry each generated image to its recipe.

compose_payload() builds the recipe JSON (schema v1); inject_payload()
embeds it as an XMP packet in PNG/JPEG/WebP; read_payload() reverses it for
a file on disk, parse_payload_bytes() for image bytes in memory.
"""

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from loguru import logger

from ..constants import __version__
from ..datatypes import MarkdownFile
from ..utils.path_resolver import relative_posix
from .context import PipelineContext
from .markdown_parser import index_md_files
from .payload_containers import (
    detect_format,
    extract_description,
    inject_jpeg,
    inject_png,
    inject_webp,
    read_jpeg,
    read_png,
    read_webp,
)
from .profiles import preset_reference_urls

MAX_JPEG_PAYLOAD = 60_000

_ERROR_CODE = re.compile(r"\bE\d{3}\b")
_ERROR_ID = re.compile(r"(?:p/|prediction[_ -]?id[:\s=]+)([A-Za-z0-9]{8,})", re.I)


def error_info(error_msg: str) -> dict[str, Any]:
    """Extract structured error details (code + provider id) from a message."""
    info: dict[str, Any] = {"message": error_msg}
    match = _ERROR_CODE.search(error_msg)
    if match:
        info["code"] = match.group(0)
    match = _ERROR_ID.search(error_msg)
    if match:
        info["id"] = match.group(1)
    return info


def compose_payload(
    ctx: PipelineContext,
    md_file: MarkdownFile,
    out_path: Path,
    error: dict[str, Any] | None = None,
) -> dict[str, Any]:
    prefix = str(ctx.profile.get("prompt_prefix", "") or "")
    suffix = str(ctx.profile.get("prompt_suffix", "") or "")
    preset_refs = preset_reference_urls(ctx.profile)
    raw = md_file["prompt"]
    instruction = f"{prefix}{raw}{suffix}".strip()
    inherited = (ctx.inherited or {}).get(str(md_file["path"]))
    inherited_from: dict[str, Any] | None = None
    if inherited:
        # The prompt of record comes from the source image; this run's own
        # wording stays as `instruction`, the source image as `inherited_from`
        # (see inherit.py for how a record is resolved).
        prompt_block = dict(inherited["prompt"])
        prefix = inherited["prefix"]
        suffix = inherited["suffix"]
        inherited_from = inherited["source"]
    else:
        prompt_block = {"raw": raw, "wrapped": instruction}
    payload: dict[str, Any] = {
        "schema": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "generator": {"name": "image-generator", "version": __version__},
        "engine": {
            "platform": ctx.platform,
            "provider": getattr(ctx.engine, "PROVIDER_NAME", ctx.platform),
        },
        "endpoint": ctx.profile.get("endpoint", ""),
        "parameters": dict(ctx.profile.get("parameters", {})),
        "prompt": prompt_block,
        "prefix": prefix,
        "suffix": suffix,
        "reference_urls": list(md_file["reference_urls"]),
        "input_file": relative_posix(md_file["path"], ctx.input_root) or md_file["path"].name,
        "media_type": str(ctx.profile.get("media_type") or "image"),
        # The key is always present; images carry the empty string (the
        # Owner's "empty value"). Video Generator fills the real duration.
        "video_duration": "",
        "output_file": out_path.name,
    }
    if inherited_from is not None:
        payload["instruction"] = instruction
        payload["inherited_from"] = inherited_from
    if preset_refs:
        payload["preset_reference_urls"] = preset_refs
    if error is not None:
        payload["error"] = error
    return payload


def fit_payload(payload: dict[str, Any], limit: int = MAX_JPEG_PAYLOAD) -> str:
    """Serialize payload, truncating error.message until it fits the limit."""
    text = json.dumps(payload, indent=2, ensure_ascii=False)
    error = payload.get("error")
    while len(text) > limit and error and error.get("message"):
        error["message"] = error["message"][: max(1, len(error["message"]) // 2)]
        text = json.dumps(payload, indent=2, ensure_ascii=False)
    return text


def failed_card_path(take: Path) -> Path:
    """Where a failed take's error card goes: beside it, never at its own name."""
    return take.with_name(f"{take.stem}_FAILED{take.suffix}")


def compose_run_payloads(ctx: PipelineContext, results: list[Any]) -> dict[str, str]:
    """Compose each payload once per run; keys are str(output path).

    Error results use the card name beside their reserved destination
    (expected_path) and carry the structured error, so placeholder and log
    stay in sync.
    """
    by_source = index_md_files(ctx.md_files)
    payloads: dict[str, str] = {}
    for result in results:
        out = result.path if result.status == "ok" else getattr(result, "expected_path", None)
        md_file = by_source.get(str(result.source_path))
        if not out or md_file is None:
            continue
        if result.status == "error":
            out = failed_card_path(out)
        error = (
            error_info(getattr(result, "error_msg", "") or "") if result.status == "error" else None
        )
        payload = compose_payload(ctx, md_file, out, error=error)
        text = (
            fit_payload(payload)
            if result.status == "error"
            else json.dumps(payload, indent=2, ensure_ascii=False)
        )
        payloads[str(out)] = text
    return payloads


def embed_payloads(
    results: list[Any],
    payloads: dict[str, str],
    skip: set[str] | None = None,
    md_files: list[Any] | None = None,
) -> None:
    """Embed each generated file's precomposed payload. Failures log and continue.

    ``skip`` holds destinations already stamped on their save event (see
    ``stamp_saved_file``) — those are never re-injected, so a file moved out of
    the output folder after it was stamped stays silent instead of erroring.
    ``md_files`` supplies each source file's own prompt for a sidecar's line 1.
    """
    by_source = index_md_files(md_files or [])
    for result in results:
        if getattr(result, "status", "") != "ok" or not getattr(result, "path", None):
            continue
        if skip and str(result.path) in skip:
            continue
        text = payloads.get(str(result.path))
        if text is None:
            continue
        try:
            source = by_source.get(str(getattr(result, "source_path", "")))
            stamp_file(result.path, result.path, text, source["prompt"] if source else "")
            logger.debug(f"Payload embedded: {result.path.name}")
        except FileNotFoundError:
            logger.warning(
                f"Payload embed skipped for {result.path.name}: the file is no "
                "longer in the output folder (moved or removed since it was written)"
            )
        except Exception as exc:
            logger.error(f"Failed to embed payload in {result.path.name}: {exc}")


def stamp_saved_file(
    ctx: PipelineContext,
    inputs: list[Any],
    event: Any,
    stamped: set[str],
) -> None:
    """Stamp the file from an engine save event, before its final name appears.

    Engines stage each saved file under a hidden ``.<name>.part`` and emit the
    save event with ``saved_path`` (the staged file) and ``final_path`` (the
    destination); the engine renames only after this callback returns. Stamping
    here guarantees the recipe is inside the file before the final name — or
    the file itself — can be seen or moved. Best effort: any failure is left
    for the end-of-run pass, so an event can never abort a batch.
    """
    if not ctx.save_payloads:
        return
    saved = getattr(event, "saved_path", None)
    if saved is None:
        return
    final = Path(getattr(event, "final_path", None) or saved)
    current = int(getattr(event, "current", 0) or 0)
    if not 1 <= current <= len(inputs):
        return
    md_file = index_md_files(ctx.md_files).get(str(inputs[current - 1].path))
    if md_file is None:
        return
    text = json.dumps(compose_payload(ctx, md_file, final), indent=2, ensure_ascii=False)
    try:
        stamp_file(Path(saved), final, text, md_file["prompt"])
    except Exception as exc:
        logger.debug(f"Payload stamp deferred for {final.name}: {exc}")
        return
    stamped.add(str(final))


def stamp_file(path: Path, final: Path, text: str, note: str = "") -> None:
    """Keep the recipe inside a picture, or in a ``<stem>.md`` sidecar for any other file.

    The sidecar is a prompt file this generator reads back: the recipe as a
    front matter block, then the note (the source file's own prompt line; an
    empty note is an empty prompt fence, else the parser would take the first
    URL as the prompt), then the source picture URLs.
    """
    if detect_format(path.read_bytes()) is not None:
        inject_payload(path, text=text)
        return
    payload = json.loads(text)
    note = note.replace("\n", " ").strip()
    prompt_lines = [note] if note else ["```prompt", "```"]
    lines = ["---", text, "---", *prompt_lines, *payload["reference_urls"]]
    final.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def inject_payload(
    path: Path, payload: dict[str, Any] | None = None, text: str | None = None
) -> None:
    """Embed payload in the file at path, replacing any previous payload.

    The existing packet is merged, not rebuilt: the recipe text in
    dc:description is replaced while every sibling element (the IDE's cull
    marks) is preserved, so a re-inject never drops marks. See
    payload_containers for the per-format writers.
    """
    data = path.read_bytes()
    if text is None:
        if payload is None:
            raise ValueError("payload or text required")
        text = json.dumps(payload, indent=2, ensure_ascii=False)
    fmt = detect_format(data)
    if fmt == "png":
        new_data = inject_png(data, text)
    elif fmt == "jpeg":
        if len(text) > MAX_JPEG_PAYLOAD:
            raise ValueError(f"payload too large for JPEG: {len(text)} bytes")
        new_data = inject_jpeg(data, text)
    elif fmt == "webp":
        new_data = inject_webp(data, text)
    else:
        raise ValueError(f"unsupported image format: {path.suffix or path.name}")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(new_data)
    os.replace(tmp, path)


def parse_payload_bytes(data: bytes) -> dict[str, Any] | None:
    """Return the recipe embedded in image bytes, or None if they carry none."""
    fmt = detect_format(data)
    if fmt == "png":
        xml = read_png(data)
    elif fmt == "jpeg":
        xml = read_jpeg(data)
    elif fmt == "webp":
        xml = read_webp(data)
    else:
        return None
    if xml is None:
        return None
    text = extract_description(xml)
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def read_payload(path: Path) -> dict[str, Any] | None:
    """Return the embedded payload, or None if the file carries none."""
    return parse_payload_bytes(path.read_bytes())
