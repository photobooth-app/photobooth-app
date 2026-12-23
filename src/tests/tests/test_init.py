import logging
import os
import stat
from pathlib import Path
from unittest.mock import patch

import pytest

from photobooth import DEMOASSETS_PATH, _copy_demo_assets_to_userdata

logger = logging.getLogger(name=None)


def test_main_instance_create_dirs_permission_error():
    from photobooth import _create_basic_folders

    with patch.object(os, "makedirs", side_effect=RuntimeError("effect: failed creating folder")):
        # emulate write access issue and ensure an exception is received to make the app fail starting.
        with pytest.raises(RuntimeError):
            _create_basic_folders()


def test_main_instance_create_dirs_permission_errorreraised_stops_starting_app():
    with patch.object(os, "makedirs", side_effect=PermissionError("effect: failed creating folder")):
        # emulate write access issue and ensure an exception is received to make the app fail starting.
        with pytest.raises(RuntimeError):
            __import__("photobooth.__init__")


@pytest.mark.parametrize("is_directory", [True, False])
def test_init_error_if_demoassets_is_no_symlink(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_directory: bool):
    monkeypatch.setattr("photobooth.USERDATA_PATH", str(tmp_path))
    target = tmp_path / "demoassets"
    if is_directory:
        target.mkdir()
    else:
        target.touch()

    with pytest.raises(RuntimeError, match="exists but is no symlink"):
        _copy_demo_assets_to_userdata()
    assert target.exists() and target.is_dir() == is_directory


def test_init_creates_and_reuses_demoassets_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("photobooth.USERDATA_PATH", str(tmp_path))
    target = tmp_path / "demoassets"

    _copy_demo_assets_to_userdata()
    if os.name == "nt":
        assert target.lstat().st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
    else:
        assert target.is_symlink()
    assert target.resolve() == DEMOASSETS_PATH.resolve()

    with patch.object(Path, "rmdir", side_effect=AssertionError), patch.object(Path, "unlink", side_effect=AssertionError):
        _copy_demo_assets_to_userdata()


def test_init_recreates_broken_demoassets_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("photobooth.USERDATA_PATH", str(tmp_path))
    target = tmp_path / "demoassets"
    old_assets = tmp_path / "old_assets"
    old_assets.mkdir()
    with patch("photobooth.DEMOASSETS_PATH", old_assets):
        _copy_demo_assets_to_userdata()
    old_assets.rmdir()
    assert not target.exists()

    _copy_demo_assets_to_userdata()

    assert target.resolve() == DEMOASSETS_PATH.resolve()


def test_init_ignores_unsupported_locale():
    import importlib
    import locale

    import photobooth

    with patch.object(locale, "setlocale", side_effect=locale.Error("unsupported locale setting")):
        importlib.reload(photobooth)
