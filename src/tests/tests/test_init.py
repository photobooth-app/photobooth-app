import logging
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from photobooth import USERDATA_PATH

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


def test_init_error_if_demoassets_is_no_symlink():
    target = Path(USERDATA_PATH, "demoassets")
    target.unlink(missing_ok=True)
    target.touch()

    try:
        with pytest.raises(RuntimeError):
            __import__("photobooth.__init__")
    finally:
        target.unlink(missing_ok=True)
        from photobooth import _copy_demo_assets_to_userdata

        _copy_demo_assets_to_userdata()


def test_init_userdata_after_init_there_is_demoassets_symlink():
    target = Path(USERDATA_PATH, "demoassets")
    target.unlink(missing_ok=True)

    # starting the app creates the symlink
    __import__("photobooth.__init__")

    if os.name == "nt":
        assert target.is_junction()
    else:
        assert target.is_symlink()


@pytest.mark.skipif(os.name == "nt", reason="POSIX broken symlink test")
def test_init_recreates_broken_demoassets_symlink(tmp_path: Path):
    from photobooth import DEMOASSETS_PATH, _copy_demo_assets_to_userdata

    target = Path(USERDATA_PATH, "demoassets")
    target.unlink(missing_ok=True)
    os.symlink(tmp_path / "does-not-exist", target, target_is_directory=True)
    assert target.is_symlink()
    assert not target.exists()

    _copy_demo_assets_to_userdata()

    assert target.is_symlink()
    assert target.exists()
    assert target.resolve() == DEMOASSETS_PATH.resolve()


def test_init_ignores_unsupported_locale():
    import importlib
    import locale

    import photobooth

    with patch.object(locale, "setlocale", side_effect=locale.Error("unsupported locale setting")):
        importlib.reload(photobooth)
