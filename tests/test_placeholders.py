"""Tests for generator-side error placeholder images."""

import re
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from image_generator.processing.context import PipelineContext
from image_generator.processing.payload import error_info, read_payload
from image_generator.processing.placeholders import (
    derive_size,
    render_placeholder,
    write_crash_placeholders,
    write_placeholders,
)


def _profile(**overrides: object) -> dict:
    profile = {
        "endpoint": "test/model",
        "parameters": {
            "aspect_ratio": "21:9",
            "resolution": "1K",
            "output_format": "png",
        },
        "media_type": "image",
        "prompt_prefix": "",
        "prompt_suffix": "",
    }
    profile.update(overrides)
    return profile


def _md(path: str = "in/b.md") -> dict:
    return {"path": Path(path), "prompt": "a castle", "reference_urls": []}


def _ok(path: Path) -> SimpleNamespace:
    return SimpleNamespace(status="ok", source_path=Path("in/a.md"), path=path, error_msg="")


def _error(
    expected: Path | None,
    msg: str = "API timeout",
    source_path: str = "in/b.md",
) -> SimpleNamespace:
    return SimpleNamespace(
        status="error",
        source_path=Path(source_path),
        path=None,
        error_msg=msg,
        expected_path=expected,
    )


ENGINE = SimpleNamespace(PROVIDER_NAME="Stub")


def _ctx(
    profile: dict,
    md_files: list,
    platform: str = "replicate",
    input_root: str | None = "in",
    save_payloads: bool = True,
) -> PipelineContext:
    return PipelineContext(
        md_files=md_files,
        engine=ENGINE,
        platform=platform,
        profile=profile,
        output_dir=Path("/tmp/out"),
        input_root=Path(input_root) if input_root else None,
        save_payloads=save_payloads,
    )


class TestWritePlaceholders:
    def test_mixed_run_writes_placeholder_with_payload(self, tmp_path):
        ok_path = tmp_path / "260831_110155-a-0.png"
        Image.new("RGB", (1584, 672), (10, 10, 10)).save(ok_path)
        expected = tmp_path / "260831_110155-b-1.png"
        results = [_ok(ok_path), _error(expected)]

        written = write_placeholders(_ctx(_profile(), [_md()]), results)

        card = tmp_path / "260831_110155-b-1_FAILED.png"
        assert written == [card]
        with Image.open(card) as img:
            assert img.size == (1584, 672)
            assert img.getpixel((5, 5)) == (200, 0, 0)
        payload = read_payload(card)
        assert payload is not None
        assert payload["input_file"] == "b.md"

    def test_all_fail_writes_card_and_log(self, tmp_path):
        expected = tmp_path / "260831_110155-b-0.png"
        results = [_error(expected)]

        written = write_placeholders(_ctx(_profile(), [_md()]), results)

        assert written == [tmp_path / "260831_110155-b-0_FAILED.png"]
        log = (tmp_path / "260831_110155-b-0_ERROR.log").read_text()
        assert "b.md" in log and "API timeout" in log

    def test_reserved_take_path_stays_empty(self, tmp_path):
        expected = tmp_path / "b-0.png"

        write_placeholders(_ctx(_profile(), [_md()]), [_error(expected)])

        assert not expected.exists()
        assert (tmp_path / "b-0_FAILED.png").exists()

    def test_engine_own_error_log_is_kept(self, tmp_path):
        expected = tmp_path / "b-0.png"
        engine_log = tmp_path / "b-0_ERROR.log"
        engine_log.write_text("engine's own")

        write_placeholders(_ctx(_profile(), [_md()]), [_error(expected)])

        assert engine_log.read_text() == "engine's own"

    def test_missing_expected_path_names_card_after_prompt(self, tmp_path):
        ctx = _ctx(_profile(parameters={}), [_md("in/scene1/b.md")])
        ctx.output_dir = tmp_path
        (tmp_path / "scene1").mkdir()
        (tmp_path / "scene1" / "b_FAILED.png").write_bytes(b"keep")

        written = write_placeholders(ctx, [_error(None, source_path="in/scene1/b.md")])

        assert written == [tmp_path / "scene1" / "b-1_FAILED.png"]
        assert (tmp_path / "scene1" / "b_FAILED.png").read_bytes() == b"keep"
        assert (tmp_path / "scene1" / "b-1_ERROR.log").exists()
        with Image.open(written[0]) as img:
            assert img.size == (1024, 1024)

    def test_crash_writes_one_run_card_for_all_inputs(self, tmp_path):
        ctx = _ctx(_profile(), [_md("in/a.md"), _md("in/b.md")])
        ctx.output_dir = tmp_path

        written = write_crash_placeholders(ctx, RuntimeError("link down"))

        assert len(written) == 1
        assert re.fullmatch(r"\d{6}_\d{6}_ERROR\.png", written[0].name)
        assert list(tmp_path.iterdir()) == written

    def test_crash_of_one_input_writes_its_own_card_and_log(self, tmp_path):
        ctx = _ctx(_profile(), [_md("in/a.md")])
        ctx.output_dir = tmp_path

        written = write_crash_placeholders(ctx, RuntimeError("link down"))

        assert [p.name for p in written] == ["a_FAILED.png"]
        assert "link down" in (tmp_path / "a_ERROR.log").read_text()

    def test_shared_error_writes_one_run_card(self, tmp_path):
        ctx = _ctx(_profile(), [_md("in/a.md"), _md("in/b.md"), _md("in/c.md")])
        ctx.output_dir = tmp_path
        results = [
            _error(tmp_path / f"{s}-0.png", msg="blank setting", source_path=f"in/{s}.md")
            for s in ("a", "b", "c")
        ]

        written = write_placeholders(ctx, results)

        assert len(written) == 1
        card = written[0]
        assert re.fullmatch(r"\d{6}_\d{6}_ERROR\.png", card.name)
        assert card.parent == tmp_path
        assert list(tmp_path.iterdir()) == [card]
        with Image.open(card) as img:
            assert img.getpixel((5, 5)) == (200, 0, 0)
        assert read_payload(card) is None

    def test_two_shared_reasons_share_one_card_listed_once(self, tmp_path):
        stems = ("a", "b", "c", "d")
        ctx = _ctx(_profile(), [_md(f"in/{s}.md") for s in stems])
        ctx.output_dir = tmp_path
        msgs = {"a": "blank setting", "b": "blank setting", "c": "flagged", "d": "flagged"}
        results = [
            _error(tmp_path / f"{s}-0.png", msg=msgs[s], source_path=f"in/{s}.md") for s in stems
        ]

        written = write_placeholders(ctx, results)

        assert len(written) == 1
        assert list(tmp_path.iterdir()) == written

    def test_unshared_error_keeps_own_card_beside_run_card(self, tmp_path):
        ok_path = tmp_path / "a-0.png"
        Image.new("RGB", (10, 10), (0, 160, 0)).save(ok_path)
        ctx = _ctx(
            _profile(),
            [_md("in/a.md"), _md("in/b.md"), _md("in/c.md"), _md("in/d.md")],
        )
        ctx.output_dir = tmp_path
        results = [
            _ok(ok_path),
            _error(tmp_path / "b-1.png", msg="blank setting", source_path="in/b.md"),
            _error(tmp_path / "c-2.png", msg="blank setting", source_path="in/c.md"),
            _error(tmp_path / "d-3.png", msg="flagged", source_path="in/d.md"),
        ]

        written = write_placeholders(ctx, results)

        assert written[0] == tmp_path / "d-3_FAILED.png"
        assert re.fullmatch(r"\d{6}_\d{6}_ERROR\.png", written[1].name)
        assert "flagged" in (tmp_path / "d-3_ERROR.log").read_text()
        assert not any(p.name.startswith(("b-", "c-")) for p in tmp_path.iterdir())
        with Image.open(ok_path) as img:
            assert img.getpixel((5, 5)) == (0, 160, 0)

    def test_video_media_type_skips_placeholders(self, tmp_path):
        ok_path = tmp_path / "260831_110155-a-0.png"
        Image.new("RGB", (10, 10), (10, 10, 10)).save(ok_path)
        expected = tmp_path / "260831_110155-b-1.png"
        results = [_ok(ok_path), _error(expected)]

        written = write_placeholders(_ctx(_profile(media_type="video"), [_md()]), results)

        assert written == []
        assert not expected.exists()

    def test_mirrors_relative_dir_of_input(self, tmp_path):
        ok_path = tmp_path / "260831_110155-a-0.png"
        Image.new("RGB", (10, 10), (10, 10, 10)).save(ok_path)
        expected = tmp_path / "scene1" / "nested" / "260831_110155-b-1.png"
        results = [
            _ok(ok_path),
            _error(expected, source_path="in/scene1/nested/b.md"),
        ]

        written = write_placeholders(_ctx(_profile(), [_md("in/scene1/nested/b.md")]), results)

        card = expected.with_name("260831_110155-b-1_FAILED.png")
        assert written == [card]
        assert card.exists()

    def test_save_payloads_false_still_writes_image(self, tmp_path):
        ok_path = tmp_path / "260831_110155-a-0.png"
        Image.new("RGB", (10, 10), (10, 10, 10)).save(ok_path)
        expected = tmp_path / "260831_110155-b-1.png"
        results = [_ok(ok_path), _error(expected)]

        written = write_placeholders(_ctx(_profile(), [_md()], save_payloads=False), results)

        card = tmp_path / "260831_110155-b-1_FAILED.png"
        assert written == [card]
        assert read_payload(card) is None

    def test_jpeg_placeholder_truncates_huge_error_payload(self, tmp_path):
        ok_path = tmp_path / "260831_110155-a-0.png"
        Image.new("RGB", (10, 10), (10, 10, 10)).save(ok_path)
        expected = tmp_path / "260831_110155-b-1.jpg"
        huge = "E005 " + "sensitive " * 10_000
        results = [_ok(ok_path), _error(expected, msg=huge)]

        written = write_placeholders(_ctx(_profile(), [_md()]), results)

        card = tmp_path / "260831_110155-b-1_FAILED.jpg"
        assert written == [card]
        payload = read_payload(card)
        assert payload is not None
        assert len(payload["error"]["message"]) < len(huge)
        assert payload["error"]["code"] == "E005"


class TestDeriveSize:
    def test_profile_aspect_ratio_and_resolution(self):
        size = derive_size(_profile(), [])
        assert size == (1584, 672)

    def test_2k_doubles(self):
        profile = _profile(
            parameters={
                "aspect_ratio": "21:9",
                "resolution": "2K",
                "output_format": "png",
            }
        )
        assert derive_size(profile, []) == (3168, 1344)

    def test_falls_back_to_successful_image(self, tmp_path):
        ok_path = tmp_path / "a.png"
        Image.new("RGB", (333, 222), (0, 0, 0)).save(ok_path)
        profile = _profile(parameters={"aspect_ratio": "7:3"})
        assert derive_size(profile, [ok_path]) == (333, 222)

    def test_unknown_aspect_and_no_image_returns_none(self):
        profile = _profile(parameters={"aspect_ratio": "7:3"})
        assert derive_size(profile, []) is None


class TestRenderPlaceholder:
    def test_red_background_with_black_text(self, tmp_path):
        path = tmp_path / "card.png"
        render_placeholder(path, "Prediction failed (E005)", (400, 200))

        with Image.open(path) as img:
            assert img.size == (400, 200)
            assert img.getpixel((5, 5)) == (200, 0, 0)
        assert read_payload(path) is None

    def test_jpeg_suffix_produces_jpeg(self, tmp_path):
        path = tmp_path / "card.jpg"
        render_placeholder(path, "boom", (400, 200))
        assert path.read_bytes()[:2] == b"\xff\xd8"

    def test_long_message_crops_overflow_without_error(self, tmp_path):
        path = tmp_path / "card.png"
        render_placeholder(path, "word " * 500, (400, 200))
        assert path.exists()


class TestErrorInfo:
    def test_extracts_code_and_id(self):
        info = error_info(
            "Async prediction failed: ModelError: flagged (E005) "
            "https://replicate.com/p/abc12345xyz"
        )
        assert info["code"] == "E005"
        assert info["id"] == "abc12345xyz"
        assert "flagged" in info["message"]

    def test_plain_message_has_no_code_or_id(self):
        info = error_info("network timeout")
        assert "code" not in info
        assert "id" not in info
