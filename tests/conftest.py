"""Keep automated tests away from the signed-in user's preferences."""

import os
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

_settings_temp = TemporaryDirectory(prefix="audiobook-test-settings-")
_settings_env = patch.dict(os.environ, {
    "AUDIOBOOK_MAKER_SETTINGS_FILE": os.path.join(_settings_temp.name, "settings.json"),
})
_settings_env.start()


def pytest_unconfigure():
    _settings_env.stop()
    _settings_temp.cleanup()


@pytest.fixture(autouse=True)
def isolate_settings(tmp_path, monkeypatch):
    from audiobook_maker import settings

    path = tmp_path / "settings.json"
    monkeypatch.setenv("AUDIOBOOK_MAKER_SETTINGS_FILE", str(path))
    monkeypatch.setattr(settings, "SETTINGS_PATH", path)
