import pytest

from photobooth.services.camera.modes import CameraModes, fit
from photobooth.services.config.groups.cameras import GroupCameraPicamera2, GroupCameraPyav


@pytest.mark.parametrize("model", [GroupCameraPicamera2, GroupCameraPyav])
@pytest.mark.parametrize("video", [(1280, 720), (0, 0), (0, 720), (1280, 0)])
def test_preview_is_based_on_video_or_falls_back_to_photo(model, video):
    config = model(cam_resolution_width=1920, cam_resolution_height=1080, video_resolution_width=video[0], video_resolution_height=video[1])
    modes = CameraModes.from_config(config)
    assert modes.video == (video if all(video) else modes.photo)
    assert modes.preview == ((640, 360) if all(video) else (960, 540))
    assert modes.lores_size(modes.video, 1920) == modes.preview
    assert modes.lores_size(modes.photo, 1920) == modes.preview  # same shape


def test_pi_encoder_limits():
    def video_lores(modes: CameraModes) -> tuple[int, int]:
        return modes.lores_size(modes.video, 1920)

    assert video_lores(CameraModes.from_config(GroupCameraPicamera2())) == (1152, 648)
    assert video_lores(CameraModes.from_config(GroupCameraPicamera2(preview_resolution_reduce_factor=1))) == (1920, 1080)


@pytest.mark.parametrize(("photo", "expected"), [((640, 480), (320, 240)), ((1920, 1080), (960, 540)), ((4656, 3496), (718, 540))])
def test_pi_video_resolution_is_independent_of_photo(photo, expected):
    modes = CameraModes(photo, (1920, 1080), 2)
    assert modes.lores_size(modes.video, 1920) == (960, 540)
    assert modes.lores_size(modes.photo, 1920) == expected


def test_live_view_of_a_photo_keeps_its_shape_within_the_video_preview():
    modes = CameraModes(photo=(4656, 3496), video=(2304, 1296), factor=2)

    assert modes.lores_size(modes.video, 1920) == (1152, 648)
    assert modes.lores_size(modes.photo, 1920) == (862, 648)
    assert fit((1920, 1080), (640, 480)) == (640, 360)
    assert fit((640, 480), (1920, 1080)) == (640, 480)  # never enlarged
