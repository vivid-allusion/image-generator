"""Vivid Allusion Image Generator — migrated to Engine interface.

Both project and standalone modes share the same Engine-based execution.
The Generator reads markdowns, loads an Engine, and calls engine.run().
"""

import os
import sys
import traceback
from pathlib import Path
from typing import Any

from loguru import logger

from .auth import get_api_key, get_api_key_interactive
from .cli import parse_args
from .constants import DEFAULT_PLATFORM, __version__
from .engine_helpers import (
    build_inputs,
    find_generator_engines_dir,
    find_project_engines_dir,
    make_engine_ctx,
)
from .engine_loader import load_engine
from .exceptions import (
    AuthenticationError,
    ConfigurationError,
    PreflightExit,
)
from .processing.context import PipelineContext
from .processing.first_run import handle_first_run
from .processing.generated_mark import mark_generated
from .processing.inherit import mark_failed_inheritance, resolve_inherited_prompts
from .processing.markdown_parser import read_markdown_files
from .processing.payload import compose_run_payloads, embed_payloads, stamp_saved_file
from .processing.placeholders import write_crash_placeholders, write_placeholders
from .processing.profiles import (
    inherit_prompt_enabled,
    load_profile_standalone,
    load_profile_project,
    profile_has_prompt_text,
)
from .processing.results import is_success, success_paths
from .utils.logging import (
    setup_logging,
    start_output_capture,
    write_run_error_log,
    write_run_logs,
)
from .utils.path_resolver import (
    create_timestamped_output_path,
    resolve_input_path,
    resolve_output_base_path,
)

# ── CLI / orchestration helpers ────────────────────────────────────────────────


def _apply_cli_overrides(profile: dict[str, Any], args: Any) -> dict[str, Any]:
    """Return a copy of profile with CLI flags merged into parameters."""
    params = dict(profile.get("parameters", {}))
    if args.force_png:
        params["force_png"] = True
    return {**profile, "parameters": params}


def _prepare_profile(
    profile: dict[str, Any], args: Any, default_platform: str = DEFAULT_PLATFORM
) -> dict[str, Any]:
    """Apply CLI overrides and resolve the active platform into the profile."""
    prepared = _apply_cli_overrides(profile, args)
    prepared["platform"] = args.platform or prepared.get("platform") or default_platform
    if getattr(args, "inherit_prompt", None) is not None:
        prepared["inherit_prompt"] = bool(args.inherit_prompt)
    return prepared


def _handle_preflight_checks(args: Any, md_files: list[Any], profile: dict[str, Any]) -> None:
    if args.cost_estimation:
        total = len(md_files)
        cost = profile.get("pricing", {}).get("base_cost", 0.0)
        logger.info(f"Estimated cost: {total} files x ${cost:.3f} = ${total * cost:.2f}")
        raise PreflightExit(0)
    if args.dry_run:
        logger.info(f"DRY RUN -- would process {len(md_files)} markdown file(s)")
        raise PreflightExit(0)


def _report_results(results: list[Any], placeholders: int = 0) -> int:
    """Summarise engine.run() results and return exit code."""
    ok = sum(1 for r in results if r.status == "ok")
    failed = sum(1 for r in results if r.status == "error")
    missing = failed - placeholders
    parts = [f"{ok} generated"]
    if placeholders:
        parts.append(f"{placeholders} placeholders written")
    if missing:
        parts.append(f"{missing} errors")
    sys.stderr.write("Complete: " + ", ".join(parts) + "\n")
    for r in results:
        if r.status == "error":
            logger.error(f"  {r.source_path.name}: {r.error_msg}")
    return 1 if failed else 0


def _resolve_payload_inheritance(ctx: PipelineContext) -> None:
    """Resolve each edit's source recipe once per run, before any engine call.

    ``ctx.inherit_failed`` holds every Markdown file that did not produce an
    inherited prompt, so the outputs that follow carry the marker suffix.
    """
    if not (ctx.save_payloads and inherit_prompt_enabled(ctx.profile)):
        return
    ctx.inherited = resolve_inherited_prompts(ctx.md_files)
    ctx.inherit_failed = {str(md["path"]) for md in ctx.md_files} - set(ctx.inherited)


def _run_card_ts(cards: list[Path]) -> str | None:
    """The stamp of the run's shared-failure card, so its run-level log matches it."""
    stamps = [p.stem.removesuffix("_ERROR") for p in cards if p.name.endswith("_ERROR.png")]
    return stamps[0] if stamps else None


def _execute_pipeline(ctx: PipelineContext) -> int:
    """Run the core generation pipeline: resolve inheritance → build inputs →
    run → report → log.

    The run-level ``_ERROR.log`` is always written when the engine run ends
    with failed items or raises (the raise is re-raised after the log) —
    unlike `ctx.logs`, it is never opt-in.
    """
    _resolve_payload_inheritance(ctx)
    inputs = build_inputs(ctx.md_files, ctx.platform, ctx.input_root, profile=ctx.profile)
    try:
        results, stamped = _run_with_progress(ctx, inputs)
    except Exception as exc:
        ts = _run_card_ts(write_crash_placeholders(ctx, exc))
        write_run_error_log(ctx, [], traceback_text=traceback.format_exc(), ts=ts)
        raise
    # For engines that send no save event; already marked files are left alone.
    for result in results:
        if is_success(result):
            mark_generated(result.source_path)
    mark_failed_inheritance(results, ctx.inherit_failed, stamped)

    payloads = compose_run_payloads(ctx, results)
    generated = success_paths(results)
    placeholders = write_placeholders(
        ctx,
        results,
        payloads=payloads if ctx.save_payloads else None,
    )
    ts = _run_card_ts(placeholders)
    if any(getattr(r, "status", "") == "error" for r in results):
        write_run_error_log(ctx, results, ts=ts)
    msgs = [r.error_msg for r in results if r.status == "error"]
    shared = sum(1 for m in msgs if msgs.count(m) > 1) if ts else 0
    covered = len(placeholders) - (1 if ts else 0) + shared
    exit_code = _report_results(results, covered)
    if ctx.logs:
        # The run card's own .log name is the run-level _ERROR.log.
        cards = [p for p in placeholders if not p.name.endswith("_ERROR.png")]
        write_run_logs(generated + cards, ctx.output_dir, ctx, payloads, results)
    if ctx.save_payloads:
        embed_payloads(results, payloads, skip=stamped, md_files=ctx.md_files)
    return exit_code


def _execute_by_settings(
    md_files: list[Any],
    load: Any,
    profile: dict[str, Any],
    make_ctx: Any,
) -> int:
    """One engine run per distinct set of per-file setting overrides."""
    groups: dict[tuple, list[Any]] = {}
    for md in md_files:
        groups.setdefault(tuple(sorted((md.get("settings") or {}).items())), []).append(md)
    codes = []
    for key, files in groups.items():
        p = {**profile, "parameters": {**profile.get("parameters", {}), **dict(key)}}
        codes.append(_execute_pipeline(make_ctx(files, load(p), p)))
    return max(codes)


def _logs_enabled(args: Any, run_mode: str) -> bool:
    """Run logs are opt-in (-l/--logs) and standalone-only."""
    return bool(getattr(args, "logs", False)) and run_mode == "standalone"


def _make_pipeline_context(
    md_files: list[Any],
    engine: Any,
    platform: str,
    profile: dict[str, Any],
    output_dir: Path,
    input_root: Path,
    args: Any,
    run_mode: str,
) -> PipelineContext:
    """Bundle run state into the shared pipeline context."""
    return PipelineContext(
        md_files=md_files,
        engine=engine,
        platform=platform,
        profile=profile,
        output_dir=output_dir,
        input_root=input_root,
        save_payloads=args.save_payloads,
        logs=_logs_enabled(args, run_mode),
        run_mode=run_mode,
        cli_args=vars(args),
    )


def _run_with_progress(
    ctx: PipelineContext, inputs: list[Any]
) -> tuple[list[Any], set[str]]:
    """Run the engine under a live Progress display.

    The display swaps the engine's private ``_on_progress`` callback for the
    duration of the run (the de-facto Generator↔Engine progress contract) and
    restores it afterwards. Each save event also stamps that file's payload
    before the engine reveals it under its final name; the returned
    ``stamped`` set holds the stamped destinations so the end-of-run pass can
    skip them.
    """
    engine = ctx.engine
    stamped: set[str] = set()

    from rich.progress import (
        BarColumn,
        Progress,
        SpinnerColumn,
        TaskProgressColumn,
        TextColumn,
        TimeElapsedColumn,
    )

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        TimeElapsedColumn(),
    ) as bar:
        task = bar.add_task("Processing...", total=len(inputs))

        def on_progress(msg: Any) -> None:
            current = getattr(msg, "current", 0)
            if current:
                bar.update(task, completed=current)
            description = getattr(msg, "message", "") or ""
            if not description:
                done = int(bar.tasks[0].completed)
                idx = min(done, len(inputs) - 1)
                description = inputs[idx].path.name
            bar.update(task, description=description)
            if getattr(msg, "saved_path", None) is not None:
                stamp_saved_file(ctx, inputs, msg, stamped)
                if 1 <= current <= len(inputs):
                    mark_generated(inputs[current - 1].path)

        original = engine._on_progress
        engine._on_progress = on_progress
        try:
            return engine.run(inputs), stamped
        finally:
            engine._on_progress = original


def _load_engine_with_ctx(
    platform: str,
    search_paths: list[Path],
    profile: dict[str, Any],
    output_dir: Path,
    api_key: str | None,
) -> Any:
    """Build an EngineLoadContext and load the engine from search_paths."""
    return load_engine(make_engine_ctx(platform, search_paths, profile, output_dir, api_key))


def _project_search_paths(output_dir: Path) -> list[Path]:
    project_engines = find_project_engines_dir(output_dir)
    if project_engines:
        return [project_engines]
    logger.info(
        "No .00_TOOLS/GENERATORS/ENGINES/ under the output tree - using the "
        "generator's own ENGINES/"
    )
    return [find_generator_engines_dir()]


def _resolve_engine_for_project(
    output_dir: Path,
    platform: str,
    profile: dict[str, Any],
    api_key: str | None,
) -> Any:
    search_paths = _project_search_paths(output_dir)
    return _load_engine_with_ctx(platform, search_paths, profile, output_dir, api_key)


# ── entry point ────────────────────────────────────────────────────────────────


def main() -> int:
    args = parse_args()
    is_project = bool(args.profile or args.input_dir or args.output_dir)
    run_mode = "project" if is_project else "standalone"
    if _logs_enabled(args, run_mode):
        start_output_capture()
    setup_logging(debug=args.debug, verbose=args.verbose)

    logger.debug("=" * 60)
    logger.debug(f"Vivid Allusion Image Generator v{__version__}")
    logger.debug("=" * 60)

    try:
        if is_project:
            return _run_project(args)
        else:
            return _run_standalone(args)
    except KeyboardInterrupt:
        logger.warning("Interrupted by user")
        return 130
    except PreflightExit as e:
        return e.exit_code
    except (AuthenticationError, ConfigurationError) as e:
        logger.error(f"Error: {e}")
        return 1
    except FileNotFoundError as e:
        logger.error(f"Error: {e}")
        return 1
    except Exception as e:
        logger.error(f"Fatal error: {e}")
        return 1


# ── run modes ──────────────────────────────────────────────────────────────────


def _run_project(args) -> int:
    if not args.output_dir:
        raise ConfigurationError("--output_dir is required in project mode")
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    profile_path = Path(args.profile) if args.profile else None
    if not profile_path:
        raise ConfigurationError("--profile is required in project mode")

    profile = _prepare_profile(load_profile_project(profile_path), args)
    platform = profile["platform"]

    input_dir = Path(args.input_dir) if args.input_dir else Path(".")

    md_files = read_markdown_files(
        input_dir,
        allow_empty_prompt=profile_has_prompt_text(profile),
        profile=profile,
        search_paths=_project_search_paths(output_dir),
    )
    if not md_files:
        raise FileNotFoundError(f"No .md files found in {input_dir}")
    _handle_preflight_checks(args, md_files, profile)

    api_key = get_api_key(platform)
    return _execute_by_settings(
        md_files,
        lambda p: _resolve_engine_for_project(output_dir, platform, p, api_key),
        profile,
        lambda files, engine, p: _make_pipeline_context(
            files, engine, platform, p, output_dir, input_dir, args, run_mode="project"
        ),
    )


def _run_standalone(args) -> int:
    search_paths = [Path(__file__).resolve().parent.parent / "ENGINES"]
    platform = DEFAULT_PLATFORM

    auto_install = args.install_default_engine or os.environ.get("STUDIOLOT_AUTO_INSTALL_ENGINE")

    result = handle_first_run(platform, search_paths, args.dry_run, auto_install)
    if result is None:
        return 1
    platform, api_key = result

    # ── active profile (STANDBY is now populated) ────────────────────────────

    try:
        profile = load_profile_standalone()
    except ConfigurationError:
        sys.stderr.write(
            "\nThanks for supplying your API key. "
            "To make the script operational, pick a profile YAML\n"
            "from image-generator/USER-FILES/02.STANDBY/ and copy it to\n"
            "image-generator/USER-FILES/03.PROFILES/, then re-run.\n"
        )
        return 1

    profile = _prepare_profile(profile, args, default_platform=platform)
    platform = profile["platform"]

    # ── check inputs before creating output dir ──────────────────────────────

    input_path = resolve_input_path(profile)
    md_files = read_markdown_files(
        input_path,
        allow_empty_prompt=profile_has_prompt_text(profile),
        profile=profile,
        search_paths=search_paths,
    )
    _handle_preflight_checks(args, md_files, profile)

    if not md_files:
        logger.warning(f"No .md files to process. Add .md files to {input_path} and re-run.")
        return 0

    # ── output directory (only created when generation is confirmed) ────────

    output_base = resolve_output_base_path(profile)
    output_dir = create_timestamped_output_path(output_base)

    # ── API key (engine existed but wizard was skipped) ──────────────────────

    if not args.dry_run and api_key is None:
        try:
            api_key = get_api_key(platform)
        except AuthenticationError:
            if sys.stdin.isatty():
                platform, api_key = get_api_key_interactive()
                profile["platform"] = platform
            else:
                raise

    # ── engine with proper profile ───────────────────────────────────────────

    return _execute_by_settings(
        md_files,
        lambda p: _load_engine_with_ctx(platform, search_paths, p, output_dir, api_key),
        profile,
        lambda files, engine, p: _make_pipeline_context(
            files, engine, platform, p, output_dir, input_path, args, run_mode="standalone"
        ),
    )


if __name__ == "__main__":
    sys.exit(main())
