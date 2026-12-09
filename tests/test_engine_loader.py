"""Tests for engine_loader module."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from image_generator.engine_helpers import _relative_dir
from image_generator.engine_loader import (
    EngineLoadContext,
    find_engine_dir,
    find_first_engine_dir,
    load_engine,
)


class TestRelativeDir:
    def test_no_input_root_returns_empty(self):
        assert _relative_dir(Path("/tmp/in/sub"), None) == ""

    def test_root_dir_returns_empty(self):
        assert _relative_dir(Path("/tmp/in"), Path("/tmp/in")) == ""

    def test_nested_dir_returns_posix_relpath(self):
        assert _relative_dir(Path("/tmp/in/a/b"), Path("/tmp/in")) == "a/b"

    def test_outside_input_root_returns_empty(self):
        assert _relative_dir(Path("/other"), Path("/tmp/in")) == ""


class TestLoadEngine:
    def test_platform_none_defaults_to_replicate(self):
        with (
            patch("image_generator.engine_loader.importlib.util.spec_from_file_location") as mock_spec,
            patch("image_generator.engine_loader.importlib.util.module_from_spec") as mock_module,
        ):
            mock_engine_class = MagicMock()
            mock_module.return_value.Engine = mock_engine_class
            mock_spec.return_value = MagicMock()

            search_paths = [Path("/fake/ENGINES")]
            ctx = EngineLoadContext(
                platform=None,
                search_paths=search_paths,
                profile={},
                output_dir="/tmp/out",
            )
            with patch.object(Path, "is_dir", return_value=True):
                load_engine(ctx)

            mock_engine_class.assert_called_once()

    def test_raises_file_not_found_when_no_engine_dir(self):
        search_paths = [Path("/nonexistent")]
        ctx = EngineLoadContext(
            platform="replicate",
            search_paths=search_paths,
            profile={},
            output_dir="/tmp/out",
        )
        with pytest.raises(FileNotFoundError, match="Engine 'replicate' not found"):
            load_engine(ctx)


class TestInstalledEngineFallback:
    def _install(self, tmp_path, monkeypatch, name="acme"):
        pkg = tmp_path / "site" / f"engine_{name}"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text(
            "class Engine:\n    def __init__(self, **kw):\n        self.kw = kw\n"
        )
        monkeypatch.syspath_prepend(str(tmp_path / "site"))
        return pkg

    def test_installed_package_is_loaded_without_folder(self, tmp_path, monkeypatch):
        self._install(tmp_path, monkeypatch)
        ctx = EngineLoadContext("acme", [tmp_path / "none"], {}, tmp_path)
        with patch("image_generator.engine_loader.subprocess.run") as run:
            engine = load_engine(ctx)
        assert engine.kw["output_dir"] == tmp_path
        run.assert_not_called()

    def test_folder_wins_over_installed_package(self, tmp_path, monkeypatch):
        self._install(tmp_path, monkeypatch)
        (tmp_path / "ENGINES" / "engine-acme").mkdir(parents=True)
        assert find_engine_dir([tmp_path / "ENGINES"], "acme") == tmp_path / "ENGINES" / "engine-acme"

    def test_find_first_engine_dir_falls_back_to_installed(self, tmp_path, monkeypatch):
        pkg = self._install(tmp_path, monkeypatch, "zzfirst")
        found = find_first_engine_dir([tmp_path / "none"])
        assert found is not None and found[1] == "zzfirst" and found[0] == pkg
