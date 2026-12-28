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
        """
        The Pi's second stream for a main stream of this size, the live view and the videos. It must fit both main streams
        and the encoder. For photos it has their shape, so the live view is not distorted.
        """
        box = min(self.photo[0], encoder_max), min(self.photo[1], encoder_max)
        size = reduced_size(*fit(self.preview, box), 1)
        if main == self.video:
            return size

        # the same as for a video, after fitting the photo into the resolution of the videos
        return reduced_size(*fit(reduced_size(*fit(main, self.video), self.factor), size), 1)
