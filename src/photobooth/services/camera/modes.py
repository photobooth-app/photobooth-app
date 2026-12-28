"""Resolutions shared by cameras with photo and video modes."""

from dataclasses import dataclass

from ..config.groups.cameras import GroupCameraPicamera2, GroupCameraPyav


def reduced_size(width: int, height: int, factor: int) -> tuple[int, int]:
    """YUV420 requires even dimensions."""
    return max(2, (width // factor) & ~1), max(2, (height // factor) & ~1)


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

    def lores_size(self, encoder_max: int) -> tuple[int, int]:
        """The Pi's second stream must fit both main streams and the encoder."""
        width, height = self.preview
        scale = min(1.0, min(self.photo[0], encoder_max) / width, min(self.photo[1], encoder_max) / height)
        return reduced_size(int(width * scale), int(height * scale), 1)
