class PipelineError(Exception):
    pass


class ProcessMachineOccupiedError(Exception):
    pass


class UserInputNotRequestedError(RuntimeError):
    """A job command like next/reject/abort arrived, but no job is waiting for it."""

    pass


class WrongMediaTypeError(Exception):
    """Used for example if videos are send to printer (which does not work even in 2025 ;)"""

    pass


class ShareParameterError(ValueError):
    pass


class ShareCommandError(RuntimeError):
    pass


class BackendNotRunning(Exception):
    pass


class RecordingFailed(RuntimeError):
    """The video is of no use: the camera dropped out or the recording failed."""


class CameraError(RuntimeError):
    pass


class CaptureFailed(CameraError):
    """This photo did not work (e.g. autofocus failed), but the camera is fine. Worth another attempt."""


class CameraBusy(CameraError):
    """A photo is being taken already."""


class CameraUnavailable(CameraError):
    """The camera is not connected, does not respond or failed permanently."""


class CameraConfigError(CameraError):
    """The camera cannot work with these settings, retrying is pointless."""
