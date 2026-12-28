import pytest

from photobooth.services.camera.modes import CameraModes
from photobooth.services.config.groups.cameras import GroupCameraPicamera2, GroupCameraPyav


@pytest.mark.parametrize("model", [GroupCameraPicamera2, GroupCameraPyav])
@pytest.mark.parametrize("video", [(1280, 720), (0, 0), (0, 720), (1280, 0)])
def test_preview_is_based_on_video_or_falls_back_to_photo(model, video):
    config = model(cam_resolution_width=1920, cam_resolution_height=1080, video_resolution_width=video[0], video_resolution_height=video[1])
    modes = CameraModes.from_config(config)
    assert modes.video == (video if all(video) else modes.photo)
    assert modes.preview == ((640, 360) if all(video) else (960, 540))
    assert modes.lores_size(1920) == modes.preview


def test_pi_encoder_limits():
    assert CameraModes.from_config(GroupCameraPicamera2()).lores_size(1920) == (1152, 648)
    assert CameraModes.from_config(GroupCameraPicamera2(preview_resolution_reduce_factor=1)).lores_size(1920) == (1920, 1080)
    assert CameraModes((640, 480), (1920, 1080), 2).lores_size(1920) == (640, 360)
