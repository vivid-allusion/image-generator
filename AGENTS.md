## Instruction Precedence

- A direct instruction from the Owner in the current conversation overrides any rule in this file.
- When such an instruction conflicts with a rule here, edit this file to resolve the conflict, then carry out the instruction.

## Agent Behaviour Rules

### General Behavior

- MUST: Ask for clarification when requirements are ambiguous
- MUST: Verify all changes work before confirming completion
- SHOULD: Run tests before committing code
- SHOULD: Provide clear explanations for complex changes
- SHOULD NOT: Make assumptions about file locations or project structure

### Error Handling

- MUST: Report errors with full context to the user
- MUST: Continue processing other items when individual items fail
- SHOULD: Suggest solutions when errors occur
- SHOULD: Validate inputs before processing
- SHOULD NOT: Silently ignore errors or warnings

## USER-FILES Protection Rules

### USER-FILES/04.INPUT/ Rules
- MUST NEVER (unless the Owner explicitly instructs that specific edit — see Instruction Precedence): edit, overwrite or delete the CONTENT of a file in USER-FILES/04.INPUT/
- MAY: move a file out of USER-FILES/04.INPUT/ (e.g. into USER-FILES/07.TEMP/) when the Owner explicitly instructs it
- CAN: read files from USER-FILES/04.INPUT/

### General USER-FILES Rules
- MUST: Never create, delete, modify, move, or rename files in USER-FILES/ without explicit permission
- MUST: Ask before any operation in USER-FILES/
- SHOULD: Read inputs from USER-FILES/04.INPUT/ and write outputs to USER-FILES/05.OUTPUT/
- SHOULD NOT: Implement any auto-cleanup or archiving features

## Project Structure Rules

- MUST: Read inputs only from USER-FILES/04.INPUT/
- MUST: Write outputs only to USER-FILES/05.OUTPUT/ with timestamps (YYMMDD_HHMMSS format)
- MUST: Mirror input folder structure into the timestamped output directory (`relative_dir` metadata on `InputFile`)

## Python Code Standards

- MUST: Use type hints for all function signatures
- MUST: Use pathlib.Path for file operations (not os.path)
- SHOULD: Keep functions under 50 lines
- SHOULD: Format with black and lint with ruff
- SHOULD: Add docstrings for all public functions

## Testing Standards

- MUST: Write tests for critical functionality
- SHOULD: Test happy paths and edge cases
- SHOULD: Mock external dependencies
- SHOULD: Keep tests fast and focused

## Configuration Management

- MUST: Use environment variables for sensitive data
- MUST: Validate configuration at startup
- SHOULD: Provide sensible defaults

## Dependency Management

- MUST: Pin exact versions in requirements.txt
- MUST: Use virtual environments
- SHOULD: Keep dependencies minimal

---

## Architecture: Engine Interface

### Core Concept
The Image Generator (Generator) delegates all API/provider logic to Engine plugins.
"The Generator orchestrates. The Engine executes. The profile configures."

### Engine Loading
- `src/engine_loader.py` — vendored loader half of the canonical Engine loader
  `~/MISC/helmer-transceiver/hhc/engines.py` (change there first, then
  re-vendor; verify with a three-way diff against VG)
- Uses `EngineLoadContext` dataclass (single param: `load_engine(ctx)`)
- Searches `search_paths` for `engine-<platform>/` directories
- Local clones take precedence over pip-installed packages (ENGINE_CONTRACT §2b)
- Corrupted local engine falls back to pip-installed package (Stub 5 fix)
- After engine load, `copy_standby_profiles()` seeds `USER-FILES/02.STANDBY/` from the engine package

### Supported Platforms
Every platform in `SUPPORTED_PLATFORMS` (`src/auth/__init__.py`), with its key variable:

| Platform | Key variable |
|---|---|
| `replicate` | `REPLICATE_API_TOKEN` |
| `fal` | `FAL_KEY` |
| `openrouter` | `OPENROUTER_API_KEY` |
| `google` | `GOOGLE_API_KEY` |
| `beeble` | `BEEBLE_API_KEY` |
| `evolink` | `EVOLINK_API_KEY` |
| `spicyapi` | `SPICY_API_KEY` |
| `openai` | `OPENAI_API_KEY` |
| `bytedance` | `ARK_API_KEY` |
| `higgsfield` | `HIGGSFIELD_API_KEY` |
| `oxen` | `OXEN_API_KEY` |
| `reapi` | `REAPI_API_KEY` |
| `yir` | `YIR_API_KEY` |

New engines are added by installing the corresponding package.

### Processing Flow

Standalone mode (TTY):
```
main() → _run_standalone()
  → handle_first_run()           # engine check → wizard → STANDBY seed
  → load_profile_standalone()    # profile from 03.PROFILES/ or 02.STANDBY/
  → _apply_cli_overrides()       # merge CLI flags into profile
  → get_api_key() / wizard       # 4-tier auth with TTY fallback
  → load_engine()                # real engine with chosen profile
  → read_markdown_files()        # parse .md inputs
  → _handle_preflight_checks()  # cost/dry-run early exit
  → _execute_pipeline()          # resolve inheritance → build_inputs → engine.run() → report
```

Path mode (`--profile --input_dir --output_dir`):
```
main() → _run_project()
  → load_profile_project()
  → _apply_cli_overrides()
  → read_markdown_files()
  → _handle_preflight_checks()
  → get_api_key(platform)
  → _resolve_engine_for_project()
  → _execute_pipeline()          # resolve inheritance → build_inputs → engine.run() → report
```

### CLI Modes
1. **Standalone mode** (no `--profile`/`--input_dir`/`--output_dir`): reads profile from `USER-FILES/03.PROFILES/` (fallback `02.STANDBY/`), inputs from `USER-FILES/04.INPUT/`, outputs to `USER-FILES/05.OUTPUT/`
2. **Path mode** (with `--profile --input_dir --output_dir`): explicit paths for all three, discovers Engine by walking up from output_dir to `.00_TOOLS/GENERATORS/ENGINES/` (`find_project_engines_dir` in `src/engine_helpers.py`). The Helmer Transceiver (`~/MISC/helmer-transceiver`, bundled by Helmer) runs the Generator this way

---

## Source File Map (current)

| File | Purpose |
|------|---------|
| `run.py` | Bootstrap: venv management, dependency install, launches `src/main_simple.py` with TTY passthrough |
| `src/main_simple.py` | Entry point, CLI routing, both run modes, engine pre-check, interactive wizard fallback |
| `src/cli.py` | argparse definition (declarative `_ARGUMENTS` list) |
| `src/engine_loader.py` | Vendored loader half of the Transceiver's `hhc/engines.py` (canonical) — `load_engine(ctx)` + `EngineLoadContext` + `copy_standby_profiles()` |
| `src/engine_helpers.py` | Engine discovery, installation, input construction (`build_inputs()` passes `relative_dir` metadata, `_relative_dir()`), loading, `print_engine_not_found()` (lists all platforms) |
| `src/engine_contract.py` | `EngineInputFile` protocol — shared contract for Engine.InputFile (requires `path`, `prompt`, `reference_urls`, `metadata`) |
| `src/processing/markdown_parser.py` | `parse_markdown()` (prompt as a single text line or a fenced prompt block; empty prompts allowed), `extract_prompt_text()`, `extract_all_image_urls()`, `read_markdown_files(allow_empty_prompt=…)` — prompted + URL parsing + directory batch reader |
| `src/processing/first_run.py` | `handle_first_run()` — engine check, wizard launch, STANDBY seeding; extracted from `_run_standalone()` |
| `src/processing/inherit.py` | Payload inheritance: `resolve_inherited_prompts()` + `fetch_image()` — reads the first reference image's recipe back as the prompt of record; best-effort, warns and falls back |
| `src/processing/profiles.py` | Profile loading (standalone + path mode) via `_parse_profile_yaml()`, empty-STANDBY guidance, `inherit_prompt_enabled()` guard |
| `src/processing/payload.py` | Generation payload: `compose_payload()` (recipe JSON schema v1, optional error field; merges an inherited prompt from `ctx.inherited`) + `error_info()` + `fit_payload()` + `compose_run_payloads()` (once-per-run composition) + `embed_payloads()` + `inject_payload()`/`read_payload()`/`parse_payload_bytes()` |
| `src/processing/placeholders.py` | Generator-side error placeholders: `write_placeholders()` + `derive_size()` + `render_placeholder()` (Pillow) |
| `src/processing/payload_containers.py` | Pure byte transforms: XMP packet serializer, PNG iTXt / JPEG APP1 / WebP `XMP ` chunk envelopes + readers, `detect_format()` |
| `src/processing/context.py` | `PipelineContext` dataclass — shared orchestration state for payload/placeholder/log stages |
| `src/processing/results.py` | `is_success()` + `success_paths()` — single source of truth for the "ok + has path" result filter |
| `src/auth/__init__.py` | 4-tier API key resolution + interactive wizard (`get_api_key_interactive`, `_prompt_platform`, `_prompt_and_save_key`, `_offer_engine_install`) |
| `src/auth/env.py` | .env file loading |
| `src/exceptions.py` | Custom exception hierarchy including `PreflightExit` |
| `src/constants.py` | Shared constants (`__version__`, `TIMESTAMP_FORMAT`, `DEFAULT_PLATFORM`) |
| `src/datatypes.py` | `MarkdownFile` TypedDict — core data structure |
| `src/utils/path_resolver.py` | Input/output path resolution with USER-FILES defaults |
| `src/utils/logging.py` | loguru console configuration + complete-run capture: `_TerminalCleaner` (ANSI strip + CR collapse), `start_output_capture()`, `captured_output()`, `write_run_logs()` (header + payload + capture + summary per-file logs), `write_run_error_log()` (always-on run-level `<YYMMDD_HHMMSS>_ERROR.log` when a run ends with failures or the engine raises) |

---

## Configuration

- Profiles: YAML files in `USER-FILES/03.PROFILES/` (production) or `USER-FILES/02.STANDBY/` (engine-seeded backup)
- Profile format: `platform`, `parameters`, `prompt_prefix`, `prompt_suffix`, `pricing`, `paths`, `delay_between_requests`
- `prompt_prefix`/`prompt_suffix` wrap each prompt; when either is non-empty the profile also admits Markdown files with an empty prompt — the prefix/suffix then forms the request.
- Profile format may include an optional top-level `reference_images` list (URLs); they are appended after each Markdown file’s own `reference_urls`.
- Profile format may include an optional top-level `inherit_prompt` boolean (default `false`): with it on, a run's *first* `reference_urls` image is fetched and its embedded recipe (if any) becomes the new file's prompt of record — text, prefix and suffix — while this run's endpoint/parameters/timestamps stay truthful, the run's own wording is kept under `instruction`, and the source is recorded under `inherited_from`. A reference without a recipe warns and falls back to the run's own prompt; the fallen-back output is renamed with a `_PROMPT_INHERITANCE_FAILED` suffix (before the extension). CLI override: `--inherit-prompt` / `--no-inherit-prompt`.
- Standby profiles are engine-owned: `02.STANDBY/` is seeded by `copy_standby_profiles()` after engine install. Starts empty (`.gitkeep` only). Content is gitignored — only `.gitkeep` is tracked.
- API keys: env vars per platform (`REPLICATE_API_TOKEN`, `FAL_KEY`, `OPENROUTER_API_KEY`, `GOOGLE_API_KEY`, `BEEBLE_API_KEY`, `EVOLINK_API_KEY`, `SPICY_API_KEY`, `OPENAI_API_KEY`, `ARK_API_KEY`, `HIGGSFIELD_API_KEY`, `OXEN_API_KEY`)
- .env file: loaded from project root on startup
- Interactive wizard: `get_api_key_interactive()` available when `sys.stdin.isatty()` — platform selection + API key save to .env

---

## Twin files — agreed vs accepted divergence (W5 M5, 2026-09-30)

W5 phase_5 settled the IG/VG twin set. Each row names the file, the
verdict, and — for a divergence — the one-line reason. **accepted divergence**
is deliberate: do not "fix" such a file back to the other Generator's copy. The
canonical Engine loader is `~/MISC/helmer-transceiver/hhc/engines.py`.

| File | Verdict | Reason |
|---|---|---|
| `src/engine_loader.py` | **re-vendored (agreed)** | the *loader half* of `hc/engines.py`; byte-identical in IG and VG and to the canonical loader body (three-way diff clean), docstring naming the canonical path. |
| `tests/conftest.py` | **agreed** | already byte-identical (6/6) across the twins — re-vendor was a no-op. |
| `src/auth/env.py` | **agreed** | the only difference was one blank line; IG's form is now shared. |
| `src/utils/logging.py` | **accepted divergence** | IG's image-pipeline run-log writer (`_TerminalCleaner`, `_build_header`/`_build_summary`, `write_run_logs(header, payload, capture, summary)`); VG's module has a different public API. |
| `src/processing/markdown_parser.py` | **accepted divergence** | IG's parser (227 lines, 10 defs) extracts still-image payloads; VG's (289, 7 defs) parses video duration/fps. |
| `src/engine_helpers.py` | **accepted divergence** | IG's helpers (173 lines, 9 defs) vs VG's (218, 10) which adds `find_generator_engines_dir` and `auto_install_engine(generator_root=…)`. |
| `src/cli.py` | **accepted divergence** | each generator's own front-end flags (IG's declarative `_ArgumentSpec` table; `--force-png` is IG-only). |
| `run.py` | **accepted divergence** | each Generator's own bootstrap and launch target. |
| `src/processing/profiles.py` | **accepted divergence** | IG's 36-line still-image profile vs VG's 86-line video profile with `normalize_legacy_profile`. |
| `src/utils/path_resolver.py` | **accepted divergence** | IG returns a `Path`; VG returns `(Path, project_name)` and uses the `_VID` output suffix. |
| `src/constants.py` | **accepted divergence** | per-Generator identity: `__version__` 2.1.0 vs 1.0.0 and `MEDIA_TYPE` IMG vs VID. |
| `src/exceptions.py` | **accepted divergence** | VG adds `ValidationError`. |
| `src/datatypes.py` | **accepted divergence** | the Markdown payload shape: VG adds `frames`/`duration`/`references`. |
| `src/engine_contract.py` | **accepted divergence** | the per-Generator mirror of the contract's interface notes. |
| `src/processing/first_run.py` | **accepted divergence** | same length, different first-run flows and helper imports (diffed, not assumed). |
| `src/main_simple.py` | **slated — kept** by Owner ruling Q3 (2026-09-30) | IG's live entry point (`pyproject.toml` console script, `run.py` target, a test import) — not dead code; no removal, no rename. |

---

## History

The chronological record (session history, known issues & technical debt,
external-repo handoffs) moved to [`docs/HISTORY.md`](docs/HISTORY.md) — it is
not loaded every turn. Read it on demand.
