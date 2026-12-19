# Vivid Allusion Image Generator

## Purpose

Image Generator (the **Generator**) processes markdown prompt files into generated images. It does not talk to any AI provider directly — all provider logic lives in **Engine** plugins ("The Generator orchestrates. The Engine executes. The profile configures."). It is run by the Helmer Transceiver (`~/MISC/helmer-transceiver`), which Helmer bundles. Supported platforms (with their API key variables):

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

## Architecture

| Component | Role |
|---|---|
| `src/` | Generator: CLI, markdown parsing, profiles, auth, payload embedding, placeholders, run logs |
| `ENGINES/engine-<platform>/` | Engine plugins (git clones or pip packages), loaded via `src/engine_loader.py` |
| `USER-FILES/03.PROFILES/` | Active profile YAML (model + parameters) — pick one from `02.STANDBY/` |

### Run modes

1. **Standalone** (no path flags): profile from `USER-FILES/03.PROFILES/`, inputs from `USER-FILES/04.INPUT/`, outputs to `USER-FILES/05.OUTPUT/YYMMDD_HHMMSS_IMG/`.
2. **Path mode** (`--profile --input_dir --output_dir`): explicit paths; Engine discovered by walking up from `output_dir` to `.00_TOOLS/GENERATORS/ENGINES/`.

## Directory Structure

```
image-generator/
├── run.py               # Bootstrap: venv + deps + launches src.main_simple
├── src/                 # Generator code
├── tests/               # pytest suite
├── ENGINES/             # Engine plugin clones (auto-installed on first run)
├── USER-FILES/
│   ├── 01.CONFIG/       # Legacy config (unused by current code)
│   ├── 02.STANDBY/      # Engine-seeded standby profiles
│   ├── 03.PROFILES/     # Active profile (copy one here from 02.STANDBY/)
│   ├── 04.INPUT/        # Markdown prompt files (read-only)
│   ├── 05.OUTPUT/       # Timestamped generation output
│   └── 07.TEMP/         # Specs, reports, scratch notes
├── requirements.txt
├── AGENTS.md
└── pyproject.toml
```

## Usage

```bash
python3 run.py                    # standalone run
python3 run.py --dry-run          # validate without API calls
python3 run.py --cost-estimation  # price the batch, no API calls
python3 run.py --verbose          # INFO-level logging
python3 run.py --debug            # DEBUG-level logging
python3 run.py --force-png        # merge force_png=true into request params
python3 run.py --no-save-payloads # skip embedding payload metadata in images
python3 run.py --install-default-engine=replicate   # first-run auto-install
python3 run.py --profile P.yaml --input_dir DIR --output_dir DIR  # path mode
python3 run.py --platform fal     # override the profile's platform
```

First run: the engine is checked, the interactive wizard installs the missing Engine automatically (no confirmation prompt), then sets the API key (saved to `.env`), and standby profiles are seeded into `02.STANDBY/`.

## Profile YAML

Copy a standby profile into `USER-FILES/03.PROFILES/` and edit:

```yaml
platform: replicate            # engine platform
endpoint: owner/model:version  # model identifier
parameters:                    # passed to the API unchanged
  aspect_ratio: "16:9"
  output_format: "png"
prompt_prefix: ""
prompt_suffix: ""
inherit_prompt: false          # true keeps the first reference image's own prompt (edit/upscale runs)
pricing:
  base_cost: 0.05              # used by --cost-estimation
paths:
  input: USER-FILES/04.INPUT   # optional overrides for standalone mode
  output: USER-FILES/05.OUTPUT
delay_between_requests: 0
```

## Markdown Input Format

Each `.md` file in the input folder is one generation job:

````markdown
---
(optional front matter)
---
```prompt
A cinematic portrait in soft lighting
```

```aspect_ratio
16:9
```

![reference](https://example.com/portrait.jpg)
https://example.com/side-view.jpg
````

- Optional `---` front matter on line 1 is skipped whole
- The prompt is the first text line, or a fenced block opened with ```` ```prompt ```` (a bare ```` ``` ```` works too); the block's contents may be empty when the profile's `prompt_prefix`/`prompt_suffix` carry the run
- A leading line that is only a markdown image (e.g. a previous generation kept as a bookmark) is ignored — the prompt is the first non-image text line, or the fenced block
- Reference images: `![](https://…)` markdown images or raw `https://` links (text-to-image works with no URLs)
- Per-file setting blocks — ```` ```aspect_ratio ````, ```` ```resolution ````, ```` ```size ````, … — set that parameter for this file. A setting block is accepted only when the profile's endpoint TOML (in the Engine) declares that setting (and, for a select, the value is one of its options); otherwise the file is rejected before any call
- A file with no prompt text at all is accepted only when the profile carries a `prompt_prefix`/`prompt_suffix` — those then form the request; otherwise it is rejected, never sent as an empty prompt
- Files are processed in natural-numeric order (`1.md`, `2.md`, `10.md`)
- Output folders mirror the input folder structure

## Outputs

```
USER-FILES/05.OUTPUT/YYMMDD_HHMMSS_IMG/
├── 1_rw-260905_150000.png    # generated image
├── 1_rw-260905_150000.log    # per-file run log (header, payload, console, summary)
└── subdir/2_rw-260905_150100.png   # mirrors nested input structure
```

- Each image embeds its generation payload (prompt, endpoint, parameters) as XMP metadata in PNG/JPEG/WebP — inspect with exiftool/ImageMagick
- With `inherit_prompt` on, an output whose prompt inheritance did not resolve keeps this run's prompt and gains a `_PROMPT_INHERITANCE_FAILED` suffix before its extension, so it is visible at a glance
- Failed generations (in a mixed run) get red error-placeholder images so the output serial stays intact
- All-failed runs exit 1 with a fallback `image_generator_<ts>.log`

## UI assets (square SVG icons)

For UI assets — square SVG icons/graphics for the Helmer UI — see
[`docs/UI-ASSETS.md`](docs/UI-ASSETS.md). It is the cold-LLM playbook: the
Recraft text-to-vector profile, the prompt recipe, the exact commands, costs,
and the gotchas. A worked example lives at
[`docs/ui-assets/examples/broken-link-red.svg`](docs/ui-assets/examples/broken-link-red.svg).

## Authentication

Four-tier resolution per platform (key variables in the table above):

1. Environment variable
2. `pass show helmer/<key>` (GPG store, optional)
3. `.env` file in the project root
4. Interactive wizard (TTY only) — prompts for platform, installs the missing Engine automatically, saves the key to `.env`

## Dependencies

`loguru`, `PyYAML`, `python-dotenv`, `rich`, `Pillow`. Engines declare their own SDK dependencies in their own `requirements.txt`.

## Protection Rules

- Never modifies files in `USER-FILES/` without explicit permission
- `04.INPUT/` is read-only; outputs go only to `05.OUTPUT/`
- No automatic archiving or cleanup of user files

## Contributing

See [`CONTRIBUTING.md`](CONTRIBUTING.md) to get involved, and [`ARCHITECTURE.md`](ARCHITECTURE.md) for how the projects fit together.
