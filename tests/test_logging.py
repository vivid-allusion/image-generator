"""Tests for terminal-faithful capture and LLM-friendly run logs."""

import io
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from PIL import Image

from image_generator.cli import parse_args
from image_generator.main_simple import _execute_pipeline, _logs_enabled, _make_pipeline_context
from image_generator.processing.context import PipelineContext
from image_generator.processing.payload import read_payload
from image_generator.utils import logging as capture_mod
from image_generator.utils.logging import (
    _TeeStream,
    _TerminalCleaner,
    start_output_capture,
    write_run_logs,
)

SAMPLE_RUN_LOG = (
    "\x1b[32mINFO\x1b[0m Starting run\n"
    "\x1b[?25lSubmitting 3 prompts\n"
    + "".join(f"\r\x1b[2K\x1b[1G[{'#' * n:<3}] {n}/3" for n in (1, 2, 3))
    + "\x1b[?25h\n"
    "\x1b[33mWARN\x1b[0m slow response\n"
    "saved a.png\nsaved b.png\nsaved c.png\n"
    "\x1b[1mComplete: \x1b[0m3 ok, 0 failed\n"
)


@pytest.fixture(autouse=True)
def _restore_streams():
    stdout, stderr = sys.stdout, sys.stderr
    yield
    sys.stdout, sys.stderr = stdout, stderr


def _clean(text: str) -> str:
    cleaner = _TerminalCleaner()
    cleaner.feed(text)
    return cleaner.text()


class TestTerminalCleaner:
    def test_strips_sgr_colours(self):
        assert _clean("a\x1b[31mred\x1b[0m b") == "ared b"

    def test_strips_cursor_and_erase_sequences(self):
        assert _clean("\x1b[?25l\x1b[2Khi\x1b[?25h") == "hi"

    def test_csi_split_across_feeds(self):
        cleaner = _TerminalCleaner()
        cleaner.feed("abc\x1b[")
        cleaner.feed("31mdef")
        assert cleaner.text() == "abcdef"

    def test_strips_osc_bel_and_st(self):
        assert _clean("\x1b]0;title\x07text") == "text"
        assert _clean("\x1b]0;title\x1b\\text") == "text"

    def test_collapses_cr_redraws(self):
        assert _clean("one\r\x1b[2Ktwo\n") == "two\n"

    def test_cr_collapse_across_feeds(self):
        cleaner = _TerminalCleaner()
        cleaner.feed("part1\r")
        cleaner.feed("part2\n")
        assert cleaner.text() == "part2\n"

    def test_flushes_partial_trailing_line(self):
        assert _clean("unfinished") == "unfinished"

    def test_preserves_plain_lines(self):
        assert _clean("a\nb\nc") == "a\nb\nc"

    def test_rich_live_session_reduces_to_final_state(self):
        raw = (
            "start\n\x1b[?25l\r\x1b[2Kframe one\r\x1b[2Kframe two\r" "\x1b[2K\x1b[?25h\nComplete\n"
        )
        assert _clean(raw) == "start\n\nComplete\n"

    def test_no_stray_fragments_from_unknown_escape(self):
        assert _clean("a\x1bZb") == "ab"


class TestTeeStream:
    def test_target_receives_raw_bytes_unchanged(self):
        target = io.StringIO()
        tee = _TeeStream(target)
        start_output_capture()
        raw = "x\x1b[2K\r\x1b]0;t\x07y\n"
        assert tee.write(raw) == len(raw)
        assert target.getvalue() == raw

    def test_capture_gets_cleaned_text(self):
        start_output_capture()
        sys.stdout.write("one\r\x1b[2Ktwo\n")
        assert capture_mod.captured_output() == "two\n"


def _md(path: str, prompt: str) -> dict:
    return {"path": Path(path), "prompt": prompt, "reference_urls": []}


def _install_stub_engine_module(monkeypatch: pytest.MonkeyPatch) -> None:
    class InputFile:
        def __init__(
            self, *, path: Path, prompt: str, reference_urls: list, metadata: dict
        ) -> None:
            self.path = path
            self.prompt = prompt
            self.reference_urls = reference_urls
            self.metadata = metadata

    module = ModuleType("engine_replicate")
    module.InputFile = InputFile
    monkeypatch.setitem(sys.modules, "engine_replicate", module)


class StubEngine:
    PROVIDER_NAME = "Stub"
    _on_progress = None

    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir

    def run(self, inputs: list) -> list[SimpleNamespace]:
        results = []
        for index, item in enumerate(inputs):
            stem = item.path.stem
            out = self.output_dir / f"{index}-{stem}.png"
            if "fail" in item.prompt:
                results.append(
                    SimpleNamespace(
                        status="error",
                        source_path=item.path,
                        path=None,
                        error_msg=(
                            "Prediction failed (E005) " "https://replicate.com/p/abc12345xyz"
                        ),
                        expected_path=out,
                        metadata={"error_log": str(self.output_dir / f"{index}-{stem}_ERROR.log")},
                    )
                )
            else:
                Image.new("RGB", (32, 32), (0, 0, 255)).save(out)
                results.append(
                    SimpleNamespace(
                        status="ok",
                        source_path=item.path,
                        path=out,
                        error_msg="",
                        expected_path=None,
                    )
                )
        return results


def _profile() -> dict:
    return {
        "profile_name": "test",
        "profile_path": "/profiles/test.yaml",
        "endpoint": "test/model",
        "parameters": {"aspect_ratio": "16:9"},
        "media_type": "image",
        "pricing": {"base_cost": 0.05},
        "prompt_prefix": "",
        "prompt_suffix": "",
    }


def _run_pipeline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    save_payloads: bool = True,
    logs: bool = True,
    fail_all: bool = False,
) -> dict[str, str]:
    _install_stub_engine_module(monkeypatch)
    md_files = [_md("in/a.md", "a castle"), _md("in/b.md", "fail request")]
    if fail_all:
        md_files = [_md("in/a.md", "fail request")]
    engine = StubEngine(tmp_path)
    start_output_capture()
    ctx = PipelineContext(
        md_files=md_files,
        engine=engine,
        platform="replicate",
        profile=_profile(),
        output_dir=tmp_path,
        input_root=Path("in"),
        save_payloads=save_payloads,
        logs=logs,
        run_mode="project",
        cli_args={"dry_run": False},
    )
    exit_code = _execute_pipeline(ctx)
    assert exit_code == 1
    # Per-file run logs only — the always-on run-level _ERROR.log is asserted
    # separately (TestRunErrorLog) so the per-file assertions stay focused.
    return {
        p.name: p.read_text() for p in tmp_path.glob("*.log") if not p.name.endswith("_ERROR.log")
    }


def _payload_section(text: str) -> str:
    return text.split("=== Payload ===\n")[1].split("\n=== Console output ===")[0].rstrip("\n")


class TestPerFileLogs:
    def test_mixed_run_writes_per_file_logs_in_order(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        logs = _run_pipeline(monkeypatch, tmp_path)

        assert set(logs) == {"0-a.log", "1-b_FAILED.log"}
        text = logs["0-a.log"]
        order = [
            text.index("=== Image Generator run log ==="),
            text.index("=== Payload ==="),
            text.index("=== Console output ==="),
            text.index("=== Run summary ==="),
        ]
        assert order == sorted(order)
        assert "generator: image-generator v" in text
        assert "run_mode: project" in text
        assert "platform: replicate" in text
        assert "engine: Stub" in text
        assert "profile: /profiles/test.yaml" in text
        assert "counts: inputs=2 generated=1 failed=1 placeholders=1" in text

    def test_payload_section_byte_identical_to_embedded_payload(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        logs = _run_pipeline(monkeypatch, tmp_path)

        payload = read_payload(tmp_path / "0-a.png")
        assert payload is not None
        expected = json.dumps(payload, indent=2, ensure_ascii=False)
        assert _payload_section(logs["0-a.log"]) == expected

    def test_error_payload_in_placeholder_log(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        logs = _run_pipeline(monkeypatch, tmp_path)

        payload = json.loads(_payload_section(logs["1-b_FAILED.log"]))
        assert payload["input_file"] == "b.md"
        assert payload["error"]["code"] == "E005"
        assert payload["error"]["id"] == "abc12345xyz"
        assert "E005" in logs["1-b_FAILED.log"].split("=== Run summary ===")[1]

    def test_summary_lists_every_input(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        logs = _run_pipeline(monkeypatch, tmp_path)

        summary = logs["0-a.log"].split("=== Run summary ===\n")[1]
        assert "a.md: ok" in summary and "output: 0-a.png" in summary
        assert "b.md: error" in summary and "code: E005" in summary

    def test_fallback_log_when_nothing_generated(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        logs = _run_pipeline(monkeypatch, tmp_path, fail_all=True)

        assert len(logs) == 1
        # The failed prompt's red card counts as its output, so the log is per-file.
        text = logs[next(iter(logs))]
        assert "=== Image Generator run log ===" in text
        assert "=== Console output ===" in text
        assert "=== Run summary ===" in text
        assert "a.md: error" in text

    def test_logs_contain_no_api_keys(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        monkeypatch.setenv("REPLICATE_API_TOKEN", "super-secret-token")
        logs = _run_pipeline(monkeypatch, tmp_path)

        for text in logs.values():
            assert "super-secret-token" not in text

    def test_logs_written_even_when_payloads_not_saved(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        logs = _run_pipeline(monkeypatch, tmp_path, save_payloads=False)

        assert read_payload(tmp_path / "0-a.png") is None
        assert "=== Payload ===" in logs["0-a.log"]


class TestFallbackWriter:
    def test_write_run_logs_with_empty_paths(self, tmp_path: Path):
        start_output_capture()
        sys.stderr.write("nothing to do\n")
        results = [
            SimpleNamespace(
                status="error",
                source_path=Path("in/a.md"),
                path=None,
                error_msg="Prediction failed (E006)",
                expected_path=None,
            )
        ]
        ctx = PipelineContext(
            md_files=[_md("in/a.md", "x")],
            engine=StubEngine(tmp_path),
            platform="replicate",
            profile=_profile(),
            output_dir=tmp_path,
            input_root=Path("in"),
            run_mode="standalone",
            cli_args={},
        )
        written = write_run_logs([], tmp_path, ctx, {}, results)
        assert len(written) == 1
        text = written[0].read_text()
        assert "=== Payload ===" not in text
        assert "=== Run summary ===" in text
        assert "code: E006" in text


class TestRealLogReplay:
    def test_sample_log_cleans_to_plain_text(self):
        out = _clean(SAMPLE_RUN_LOG)

        assert "\x1b" not in out
        assert len(out) < 100_000
        assert "Complete: " in out
        assert len(out.splitlines()) > 5


def test_default_run_writes_no_log(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    logs = _run_pipeline(monkeypatch, tmp_path, logs=False)

    assert logs == {}
    assert [p.name for p in tmp_path.glob("*.log") if not p.name.endswith("_ERROR.log")] == []
    # The run had a failed item, so the always-on run-level ERROR log exists.
    assert len(list(tmp_path.glob("??????_??????_ERROR.log"))) == 1
    assert (tmp_path / "0-a.png").exists()
    assert (tmp_path / "1-b_FAILED.png").exists()
    assert not (tmp_path / "1-b.png").exists()


def test_logs_flag_writes_log(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    logs = _run_pipeline(monkeypatch, tmp_path, logs=True)

    assert set(logs) == {"0-a.log", "1-b_FAILED.log"}


class TestLogsFlag:
    def test_parse_args_default_logs_off(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(sys, "argv", ["prog"])
        assert parse_args().logs is False

    @pytest.mark.parametrize("argv", [["prog", "-l"], ["prog", "--logs"]])
    def test_parse_args_l_short_and_long(
        self, monkeypatch: pytest.MonkeyPatch, argv: list[str]
    ):
        monkeypatch.setattr(sys, "argv", argv)
        assert parse_args().logs is True

    @pytest.mark.parametrize(
        ("logs", "run_mode", "expected"),
        [
            (True, "standalone", True),
            (False, "standalone", False),
            (True, "project", False),
            (False, "project", False),
        ],
    )
    def test_logs_enabled_is_standalone_only(
        self, logs: bool, run_mode: str, expected: bool
    ):
        assert _logs_enabled(SimpleNamespace(logs=logs), run_mode) is expected


def test_make_pipeline_context_resolves_logs(tmp_path: Path):
    args = SimpleNamespace(save_payloads=True, logs=True)
    engine = StubEngine(tmp_path)

    def _ctx(run_mode: str) -> PipelineContext:
        return _make_pipeline_context(
            md_files=[_md("in/a.md", "a castle")],
            engine=engine,
            platform="replicate",
            profile=_profile(),
            output_dir=tmp_path,
            input_root=Path("in"),
            args=args,
            run_mode=run_mode,
        )

    assert _ctx("standalone").logs is True
    assert _ctx("project").logs is False


class TestRunErrorLog:
    """The run-level ``<YYMMDD_HHMMSS>_ERROR.log`` — always on after failures.

    Unlike the opt-in per-file run logs, this summary is written whenever a
    run ends with at least one failed item, or when the engine raises.
    """

    def test_failed_run_writes_run_error_log(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        _run_pipeline(monkeypatch, tmp_path)

        run_logs = list(tmp_path.glob("??????_??????_ERROR.log"))
        assert len(run_logs) == 1
        text = run_logs[0].read_text()
        assert "=== Image Generator run failure log ===" in text
        assert "tool: image-generator v" in text
        assert "run_mode: project" in text
        assert "profile: /profiles/test.yaml" in text
        assert "input_root: in" in text
        assert "counts: ok=1 failed=1" in text
        assert "failed: b.md" in text
        assert f"error_log: {tmp_path / '1-b_ERROR.log'}" in text
        assert "traceback:" not in text

    def test_shared_failure_card_shares_the_run_error_log_stem(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        _install_stub_engine_module(monkeypatch)
        ctx = PipelineContext(
            md_files=[_md("in/a.md", "fail one"), _md("in/b.md", "fail two")],
            engine=StubEngine(tmp_path),
            platform="replicate",
            profile=_profile(),
            output_dir=tmp_path,
            input_root=Path("in"),
            save_payloads=True,
            logs=True,
            run_mode="project",
            cli_args={"dry_run": False},
        )

        assert _execute_pipeline(ctx) == 1

        cards = list(tmp_path.glob("??????_??????_ERROR.png"))
        assert len(cards) == 1
        log = cards[0].with_suffix(".log")
        text = log.read_text()
        assert "=== Image Generator run failure log ===" in text
        assert "failed: a.md" in text and "failed: b.md" in text
        assert "Prediction failed (E005)" in text
        assert not any(p.name.startswith(("0-", "1-")) for p in tmp_path.iterdir())

    def test_engine_crash_card_shares_the_run_error_log_stem(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        class ExplodingEngine:
            PROVIDER_NAME = "Boom"
            _on_progress = None

            def run(self, inputs: list) -> list:
                raise RuntimeError("provider exploded")

        _install_stub_engine_module(monkeypatch)
        ctx = PipelineContext(
            md_files=[_md("in/a.md", "a castle"), _md("in/b.md", "a tram")],
            engine=ExplodingEngine(),
            platform="replicate",
            profile=_profile(),
            output_dir=tmp_path,
            input_root=Path("in"),
            save_payloads=False,
            logs=False,
            run_mode="project",
            cli_args={},
        )

        with pytest.raises(RuntimeError):
            _execute_pipeline(ctx)

        cards = list(tmp_path.glob("??????_??????_ERROR.png"))
        assert len(cards) == 1
        assert "provider exploded" in cards[0].with_suffix(".log").read_text()
        assert sorted(p.suffix for p in tmp_path.iterdir()) == [".log", ".png"]

    def test_run_error_log_written_without_logs_flag(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        logs = _run_pipeline(monkeypatch, tmp_path, logs=False)

        assert logs == {}
        run_logs = list(tmp_path.glob("??????_??????_ERROR.log"))
        assert len(run_logs) == 1
        assert "failed: b.md" in run_logs[0].read_text()

    def test_successful_run_writes_no_run_error_log(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        _install_stub_engine_module(monkeypatch)
        ctx = PipelineContext(
            md_files=[_md("in/a.md", "a castle")],
            engine=StubEngine(tmp_path),
            platform="replicate",
            profile=_profile(),
            output_dir=tmp_path,
            input_root=Path("in"),
            save_payloads=False,
            logs=False,
            run_mode="project",
            cli_args={},
        )

        assert _execute_pipeline(ctx) == 0
        assert list(tmp_path.glob("??????_??????_ERROR.log")) == []

    def test_engine_exception_writes_run_error_log_and_reraises(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        class ExplodingEngine:
            PROVIDER_NAME = "Boom"
            _on_progress = None

            def run(self, inputs: list) -> list:
                raise RuntimeError("provider exploded")

        _install_stub_engine_module(monkeypatch)
        ctx = PipelineContext(
            md_files=[_md("in/a.md", "a castle")],
            engine=ExplodingEngine(),
            platform="replicate",
            profile=_profile(),
            output_dir=tmp_path,
            input_root=Path("in"),
            save_payloads=False,
            logs=False,
            run_mode="project",
            cli_args={},
        )

        with pytest.raises(RuntimeError, match="provider exploded"):
            _execute_pipeline(ctx)

        run_logs = list(tmp_path.glob("??????_??????_ERROR.log"))
        assert len(run_logs) == 1
        text = run_logs[0].read_text()
        assert "counts: ok=0 failed=0" in text
        assert "traceback:" in text
        assert "RuntimeError: provider exploded" in text
