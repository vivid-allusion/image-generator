"""handle_first_run hands the engine the system temp folder."""

import tempfile
from pathlib import Path
from unittest.mock import patch

from image_generator.processing import first_run


def test_engine_output_dir_is_system_tempdir(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    with (
        patch.object(first_run, "find_first_engine_dir", return_value=(tmp_path, "replicate")),
        patch.object(first_run, "make_engine_ctx") as make_ctx,
        patch.object(first_run, "load_engine_or_install"),
    ):
        first_run.handle_first_run("replicate", [tmp_path], True, None)
    assert make_ctx.call_args.args[3] == tmp_path
