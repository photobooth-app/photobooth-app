"""
Testing virtual camera Backend
"""

import importlib
import logging
import os

import pytest
from pydantic import ValidationError

from photobooth.appconfig import AppConfig, appconfig
from photobooth.services.config.groups.actions import CollageProcessing, SingleImageProcessing
from photobooth.services.config.groups.mediaprocessing import GroupMediaprocessing
from photobooth.services.config.migrations import migrate_config
from photobooth.services.config.migrations.texts import migrate_legacy_texts
from photobooth.services.config.models.models import ImageElementConfig, TextElementConfig

logger = logging.getLogger(name=None)


@pytest.fixture()
def run_around_tests():
    # slightly modified fixture to ensure it's executed as expected during tests.
    # modify config, autouse fixture resets in next statement and shall give default values.
    appconfig.common.logging_level = "WARNING"

    yield

    appconfig.reset_defaults()

    assert appconfig.common.logging_level == AppConfig().common.logging_level


def test_appconfig_singleton():
    # modify config:
    appconfig.common.logging_level = "WARNING"
    assert appconfig.common.logging_level == "WARNING"
    assert not AppConfig().common.logging_level == "WARNING"


def test_appconfig_singleton_reset_defaults_manually():
    # modify config:
    appconfig.common.logging_level = "WARNING"
    assert appconfig.common.logging_level == "WARNING"
    assert not AppConfig().common.logging_level == "WARNING"

    appconfig.reset_defaults()

    assert appconfig.common.logging_level == AppConfig().common.logging_level


def test_appconfig_singleton_reset_autouse_fixture(run_around_tests):
    # autoreset works:

    assert appconfig.common.logging_level == "WARNING"


def test_config_references():
    cfg1 = AppConfig()
    cfg2 = cfg1.common
    assert cfg1.common is cfg2


def test_config_references_deep():
    cfg1 = AppConfig()
    cfg2 = cfg1.common.logging_level
    assert cfg1.common.logging_level is cfg2


def test_config_references_deep_changes():
    cfg1 = AppConfig()
    cfg2 = cfg1

    assert cfg1 is cfg2
    cfg2.common.logging_level = "ERROR"
    assert cfg1 is cfg2
    assert cfg1.common.logging_level == "ERROR"
    assert cfg2.common.logging_level == "ERROR"


@pytest.fixture()
def illegalconfig():
    with open(".env.test", "w") as tmpf:
        tmpf.write("common__logging_level=illegalentry")

    yield

    os.remove(".env.test")


def test_config_validation_error(illegalconfig):
    with pytest.raises(SystemExit):
        import photobooth.appconfig

        importlib.reload(photobooth.appconfig)


def test_migrate_legacy_texts_single_image():
    config = SingleImageProcessing.model_validate(migrate_legacy_texts({"texts_enable": True, "texts": [{"text": "legacy", "rotate": 5}]}))

    assert config.elements_enable is True
    assert len(config.elements) == 1
    assert isinstance(config.elements[0], TextElementConfig)
    assert config.elements[0].text == "legacy"
    assert config.elements[0].rotate == 5
    assert "texts" not in config.model_dump()


def test_migrate_legacy_texts_collage():
    config = CollageProcessing.model_validate(
        migrate_legacy_texts({"merge_definition": [], "canvas_texts_enable": True, "canvas_texts": [{"text": "legacy"}]}, "canvas_")
    )

    assert config.canvas_elements_enable is True
    assert isinstance(config.canvas_elements[0], TextElementConfig)
    assert config.canvas_elements[0].text == "legacy"


def test_migrate_legacy_texts_new_key_wins():
    config = SingleImageProcessing.model_validate(migrate_legacy_texts({"texts": [{"text": "old"}], "elements": [{"type": "text", "text": "new"}]}))

    assert len(config.elements) == 1
    assert isinstance(config.elements[0], TextElementConfig)
    assert config.elements[0].text == "new"


def test_canvas_elements_mixed_and_untyped():
    font = "userdata/demoassets/fonts/Roboto-Bold.ttf"
    logo = "userdata/demoassets/frames/frame_image_photobooth-app.png"
    config = SingleImageProcessing.model_validate({"elements": [{"text": "untyped", "font": font}, {"type": "image", "image": logo}]})

    assert isinstance(config.elements[0], TextElementConfig)
    assert isinstance(config.elements[1], ImageElementConfig)

    # roundtrip as stored in config file / database
    assert SingleImageProcessing.model_validate(config.model_dump(mode="json")) == config


def test_fast_resampling_only_for_display():
    settings = {"full_resampling_method": "fast", "display_resampling_method": "fast"}
    with pytest.raises(ValidationError):
        GroupMediaprocessing.model_validate(settings)

    migrated = migrate_config({"mediaprocessing": settings})
    config = GroupMediaprocessing.model_validate(migrated["mediaprocessing"])
    assert config.full_resampling_method == "bicubic"
    assert config.display_resampling_method == "fast"
    fields = GroupMediaprocessing.model_json_schema()["properties"]
    assert fields["full_resampling_method"]["enum"] == ["bilinear", "bicubic", "lanczos"]
    assert "fast" in fields["display_resampling_method"]["enum"]


def test_appconfig_generates_fresh_secret_on_reset(tmp_path):
    from pydantic_settings import SettingsConfigDict

    class FreshConfig(AppConfig):
        model_config = SettingsConfigDict(json_file=tmp_path / "config.json")

    first = FreshConfig()
    second = FreshConfig()
    assert first.misc.secret.get_secret_value() != second.misc.secret.get_secret_value()


def test_persist_is_atomic_and_preserves_existing_on_failure(tmp_path, monkeypatch):
    from pydantic_settings import SettingsConfigDict

    path = tmp_path / "config.json"

    class AtomicConfig(AppConfig):
        model_config = SettingsConfigDict(json_file=path)

    cfg = AtomicConfig()
    cfg.persist()
    original = path.read_text(encoding="utf-8")

    monkeypatch.setattr("os.replace", lambda _src, _dst: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        cfg.persist()

    assert path.read_text(encoding="utf-8") == original
    assert not list(tmp_path.glob(".*.tmp"))


def test_migrate_legacy_camera_orientations_and_exif_range():
    import io

    import piexif
    from PIL import Image, ImageOps

    from photobooth.services.backends.utils.rotate_exif import set_exif_orientation
    from photobooth.services.config.groups.cameras import GroupCameras

    legacy_cases = {
        "5: 90°": ("5: 90° mirrored", 5, [1, 3, 2, 4]),
        "6: 90° mirrored": ("6: 90°", 6, [3, 1, 4, 2]),
        "7: 270°": ("7: 270° mirrored", 7, [4, 2, 3, 1]),
        "8: 270° mirrored": ("8: 270°", 8, [2, 4, 1, 3]),
    }

    for legacy, (expected_label, expected_tag, expected_pixels) in legacy_cases.items():
        migrated = migrate_config(
            {
                "cameras": {
                    "backend_stills_id": "Virtual0",
                    "backend_video_id": "Virtual0",
                    "backend_multicam_id": "Virtual0",
                    "group_backends": [
                        {
                            "id": "Virtual0",
                            "backend_config": {"backend_type": "VirtualCamera", "orientation": legacy},
                        }
                    ],
                }
            }
        )
        cameras = GroupCameras.model_validate(migrated["cameras"])
        assert cameras.group_backends[0].backend_config.orientation == expected_label

        img = Image.new("L", (2, 2))
        img.putdata([1, 2, 3, 4])
        img.info["exif"] = piexif.dump({"0th": {piexif.ImageIFD.Orientation: expected_tag}})
        assert list(ImageOps.exif_transpose(img).get_flattened_data()) == expected_pixels

    jpeg_buf = io.BytesIO()
    Image.new("RGB", (4, 4)).save(jpeg_buf, format="JPEG")
    jpeg_bytes = jpeg_buf.getvalue()

    for invalid in ("0: invalid", "-1: invalid", "9: invalid", "10: invalid"):
        with pytest.raises(ValueError, match="invalid orientation choice"):
            set_exif_orientation(jpeg_bytes, invalid)  # type: ignore[arg-type]


def _camera(camera_id: str, backend_type: str, enabled: bool = True) -> dict:
    return {"id": camera_id, "enabled": enabled, "backend_config": {"backend_type": backend_type}}


def _migrate_cameras(cameras: dict):
    from photobooth.services.config.groups.cameras import GroupCameras

    migrated = GroupCameras.model_validate(migrate_config({"cameras": cameras})["cameras"])
    assert list(migrated.save_issues()) == []

    return migrated


def test_migrate_digicamcontrol_gives_its_roles_to_another_camera():
    cameras = _migrate_cameras(
        {
            "backend_stills_id": "digicam1",
            "backend_video_id": "virtual1",
            "backend_multicam_id": "digicam1",
            "group_backends": [_camera("digicam1", "Digicamcontrol"), _camera("disabled", "WebcamPyav", False), _camera("virtual1", "VirtualCamera")],
        }
    )

    assert [backend.id for backend in cameras.group_backends] == ["disabled", "virtual1"]
    assert (cameras.backend_stills_id, cameras.backend_video_id, cameras.backend_multicam_id) == ("virtual1",) * 3


def test_migrate_digicamcontrol_only_adds_a_virtual_camera():
    data = {
        "backend_stills_id": "digicam1",
        "backend_video_id": "digicam1",
        "backend_multicam_id": "digicam1",
        "group_backends": [_camera("digicam1", "Digicamcontrol")],
    }

    cameras = _migrate_cameras(data)

    assert [backend.backend_config.backend_type for backend in cameras.group_backends] == ["VirtualCamera"]
    assert cameras.backend_stills_id == cameras.group_backends[0].id
    # read again as long as the config is not saved, the result must not change
    assert _migrate_cameras(data).group_backends[0].id == cameras.group_backends[0].id
    assert data["group_backends"][0]["id"] == "digicam1"  # the input is left as it was


def test_migrate_digicamcontrol_in_a_config_using_indices():
    """to be removed together with migrate_indices"""
    cameras = _migrate_cameras(
        {
            "index_backend_stills": 0,
            "index_backend_video": 1,
            "index_backend_multicam": 0,
            "group_backends": [
                {"enabled": True, "backend_config": {"backend_type": "Digicamcontrol"}},
                {"enabled": True, "backend_config": {"backend_type": "VirtualCamera"}},
            ],
        }
    )

    assert [backend.backend_config.backend_type for backend in cameras.group_backends] == ["VirtualCamera"]
    assert cameras.backend_video_id == cameras.backend_stills_id == cameras.group_backends[0].id
