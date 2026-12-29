# Architecture — how the projects fit together

The host app is a desktop app for making films with AI. This page describes where the
Image Generator sits in the host app and the Transceiver, and how the pieces
talk to each other, so you know where a change belongs.

## The three nodes

```
Local machine ──▶ B2 bucket ──▶ AI APIs
(project files,   (media as       (Replicate, Fal,
 markdown, host app) public URLs)    Google, OpenRouter, Evolink…)
```

1. **Local machine** — your projects live as ordinary folders. Markdown files
   describe what to generate; the host app is the interface.
2. **B2 object storage** — the bridge. Remote models can only read media they
   can fetch by public URL, so media is uploaded to a bucket before a prompt
   references it.
3. **AI APIs** — receive a prompt plus media URLs and return generated images,
   video, or text.

## The pieces

- **The host app** — the desktop app. It manages projects, presets and the
  generation queue, decides *what* to run, and composes the configuration for
  each run. It bundles the Transceiver.
- **The Transceiver** — runs the Generators
  for the host app, passing `--profile --input_dir --output_dir` (path mode). Its
  `hthc/engines.py` is the canonical Engine loader; this repo's
  `src/engine_loader.py` is the vendored loader half.
- **Generators (`image-generator`, `video-generator`)** — the generation scripts.
  Image Generator makes images; Video Generator makes video. A Generator parses
  the inputs, loads an Engine, runs the generation, and writes the results and
  logs.
- **Engines (`engine-*`)** — thin, uniform wrappers around one provider's SDK
  each. They hold the provider-specific logic and endpoint metadata.
- **Extensions** — community apps, in-process plugins, and utilities, built from
  the `extension-starter-*` templates.

> **The core contract: the Generator orchestrates, the Engine executes, the
> profile configures.** A Generator never imports a provider SDK directly — it
> calls the Engine. That is what lets new models and providers drop in without
> touching the generation scripts.

## The data model

### Markdown files

A job is a Markdown file (parsed by `src/processing/markdown_parser.py`
and `src/processing/settings_blocks.py`):

````
---
optional front matter on line 1
---
```prompt
the prompt
```

```aspect_ratio
16:9
```

![](url-to-a-reference-image)
https://example.com/another-reference.jpg
````

- Optional `---` front matter on line 1 is skipped whole.
- The prompt is the first text line, or a ```` ```prompt ```` fence (a bare
  fence works too). It may be empty when the profile's prefix/suffix carries
  the run (an edit or upscale profile, typically).
- A leading line that is only an image (a bookmark of a previous generation) is
  ignored.
- References are `![](https://…)` images or raw `https://` links.
- Per-file setting blocks (```` ```aspect_ratio ````, ```` ```resolution ````,
  ```` ```size ````, …) are accepted only when the profile's endpoint TOML in
  the Engine declares that setting; otherwise the file is rejected before any
  call.

### The sidecar

Every generated image or video gets a matching `.md` sidecar holding its public
URL. The sidecar *is* the next Markdown file — syncing creates Markdown files, so there is no
separate "make a Markdown file" step.

### Copy forward, keep everything

Generated files are never moved or deleted. Keepers are **copied** forward into
the next stage; the output archive keeps growing, newest first. Any keeper can
re-enter any input list, so the pipeline is iterative rather than linear.

## Profiles and endpoints

A **profile** is the configuration for one run: platform, endpoint, parameters,
prompt prefix/suffix, and paths. When you generate from the host app, the profile is
*composed* for you by the host app from the application instance plus the selected prompt
preset. Run a Generator standalone and it reads a profile from its own
`USER-FILES/03.PROFILES/` folder instead.

A composed profile may also carry an optional top-level `reference_images`
list — a preset’s embedded reference media — whose URLs are appended after
each Markdown file’s own reference bullets before they reach the Engine.

**Endpoint definitions** (the catalog of models and their parameters) live in
the Engine repos as TOML files. Adding a model is usually a single TOML file —
one of the highest-impact contributions you can make.

## Where your change belongs

| Change | Repo / area |
|---|---|
| App behaviour, project model, sync, queue | The host app |
| Running Generators, the Engine loader | The Transceiver |
| A new model endpoint or provider parameter | the relevant `engine-*` repo (TOML catalog) |
| Provider SDK logic, auth, request shaping | the relevant `engine-*` repo (Engine code) |
| Generation behaviour for images | `image-generator` |
| Generation behaviour for video | `video-generator` |
| A community app, plugin, or utility | start from `extension-starter-*` |

Interface changes follow one rule: **`engine-replicate` is the reference.** A
change to the Engine interface lands there first, is proven by its tests, and is
then rolled out to the other Engines.
