"""Resolutions shared by cameras with photo and video modes."""

from dataclasses import dataclass

from ..config.groups.cameras import GroupCameraPicamera2, GroupCameraPyav


def reduced_size(width: int, height: int, factor: int) -> tuple[int, int]:
    """YUV420 requires even dimensions."""
    return max(2, (width // factor) & ~1), max(2, (height // factor) & ~1)


def fit(size: tuple[int, int], box: tuple[int, int]) -> tuple[int, int]:
    """size scaled down into box, keeping its shape"""
    width, height = size
    if width <= box[0] and height <= box[1]:
        return size
    if width * box[1] >= height * box[0]:  # wider than the box
        return box[0], height * box[0] // width
    return width * box[1] // height, box[1]


@dataclass(frozen=True)
class CameraModes:
    photo: tuple[int, int]
    video: tuple[int, int]
    factor: int

    @classmethod
    def from_config(cls, config: GroupCameraPicamera2 | GroupCameraPyav):
        photo = config.cam_resolution_width, config.cam_resolution_height
        video = config.video_resolution_width, config.video_resolution_height
        return cls(photo, video if all(video) else photo, config.preview_resolution_reduce_factor)

    @property
    def preview(self) -> tuple[int, int]:
        return reduced_size(*self.video, self.factor)

    def lores_size(self, main: tuple[int, int], encoder_max: int) -> tuple[int, int]:
        """Fit each Pi stream independently to the encoder, keeping the shape of its main stream."""
        target = reduced_size(*fit(main, self.video), self.factor)
        return reduced_size(*fit(target, (encoder_max, encoder_max)), 1)
