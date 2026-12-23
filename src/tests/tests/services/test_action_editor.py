from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from photobooth.container import container
from photobooth.services.config.groups.actions import CollageProcessing, SingleImageProcessing
from photobooth.services.config.models.models import CollageMergeDefinition
from photobooth.utils.exceptions import LayoutInvalidError, LayoutRenderBusyError

editor = container.action_editor_service


@pytest.fixture(scope="module", autouse=True)
def _container():
    container.reload()
    yield
    container.stop()


@pytest.fixture
def photo(tmp_path: Path):
    """The camera returns a new red photo that is owned by the caller."""
    path = tmp_path / "camera.jpg"
    Image.new("RGB", (120, 80), "red").save(path)
    with patch.object(container.acquisition_service, "wait_for_still_file", return_value=path) as capture:
        yield capture


def test_test_shoot_with_camera():
    items = container.mediacollection_service.count()
    originals = set(Path("media/camera_original").iterdir())
    stats = container.information_service._gather_stats_counter()

    result = editor.test_shoot(SingleImageProcessing())

    with Image.open(BytesIO(result)) as image:
        assert image.format == "JPEG"
    assert container.mediacollection_service.count() == items
    assert set(Path("media/camera_original").iterdir()) == originals
    assert [row.count for row in container.information_service._gather_stats_counter()] == [row.count for row in stats]


def test_photo_is_removed(photo):
    editor.test_shoot(SingleImageProcessing())
    assert not photo.return_value.exists()


def test_collage_uses_one_photo_for_all_captures(photo):
    slots = [CollageMergeDefinition(pos_x=x, pos_y=0, width=100, height=100) for x in (0, 100)]
    result = editor.test_shoot(CollageProcessing(canvas_width=200, canvas_height=100, merge_definition=slots))
    photo.assert_called_once()
    with Image.open(BytesIO(result)) as image:
        assert image.size == (200, 100)
        for x in (50, 150):
            pixel = image.getpixel((x, 50))
            assert isinstance(pixel, tuple) and pixel[0] > 240 and pixel[1] < 10


def test_no_photo_for_invalid_draft(photo):
    with pytest.raises(LayoutInvalidError):
        editor.test_shoot(CollageProcessing(merge_definition=[]))
    photo.assert_not_called()


def test_only_one_render_at_a_time(photo):
    with editor._render_folder():
        with pytest.raises(LayoutRenderBusyError):
            editor.test_shoot(SingleImageProcessing())
    photo.assert_not_called()


def test_works_again_after_failed_capture(photo):
    photo.side_effect = TimeoutError("no photo")
    with pytest.raises(TimeoutError):
        editor.test_shoot(SingleImageProcessing())
    photo.side_effect = None
    assert editor.test_shoot(SingleImageProcessing())
