"""Tests for auth module."""

import os
from unittest.mock import patch

import pytest

from image_generator.auth import get_api_key
from image_generator.exceptions import AuthenticationError


class TestGetApiKey:
    def test_from_environment(self):
        with patch.dict(os.environ, {"REPLICATE_API_TOKEN": "r8_test123"}):
            key = get_api_key("replicate")
            assert key == "r8_test123"

    def test_from_environment_fal(self):
        with patch.dict(os.environ, {"FAL_KEY": "fal_test456"}):
            key = get_api_key("fal")
            assert key == "fal_test456"

    def test_missing_key_raises(self):
        with patch.dict(os.environ, {}, clear=True):
            with patch("image_generator.auth.env.load_dotenv"):
                with pytest.raises(AuthenticationError, match="No API key found"):
                    get_api_key("replicate")

    def test_unknown_platform_uses_convention(self):
        key_name = "CUSTOM_API_KEY"
        with patch.dict(os.environ, {key_name: "val"}):
            key = get_api_key("custom")
            assert key == "val"


class TestProviderList:
    def _engine(self, root, platform, body):
        pkg = root / f"engine-{platform}" / f"engine_{platform}"
        pkg.mkdir(parents=True)
        (pkg / "metadata.py").write_text(body)

    def test_fleet_list_has_reapi_and_yir(self):
        from image_generator.auth import CORE_ENGINE_PLATFORMS, _key_name, supported_platforms

        assert {"reapi", "yir"} <= set(CORE_ENGINE_PLATFORMS)
        assert set(CORE_ENGINE_PLATFORMS) <= set(supported_platforms())
        assert _key_name("yir") == "YIR_API_KEY"
        assert _key_name("fal") == "FAL_KEY"

    def test_engine_metadata_names_its_key(self, tmp_path, monkeypatch):
        from image_generator.auth import _key_name, supported_platforms

        self._engine(tmp_path / "ENGINES", "zeta", 'API_KEY_ENV_VAR = "ZETA_TOKEN"\n')
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(
            "image_generator.engine_helpers.find_generator_engines_dir", lambda: tmp_path / "ENGINES"
        )
        assert "zeta" in supported_platforms()
        assert _key_name("zeta") == "ZETA_TOKEN"

    def test_broken_metadata_is_skipped(self, tmp_path, monkeypatch):
        from image_generator.auth import _key_name, supported_platforms

        self._engine(tmp_path / "ENGINES", "bad", "raise RuntimeError('boom')\n")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(
            "image_generator.engine_helpers.find_generator_engines_dir", lambda: tmp_path / "ENGINES"
        )
        assert "bad" not in supported_platforms()
        assert _key_name("bad") == "BAD_API_KEY"
