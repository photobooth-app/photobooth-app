class PipelineError(Exception):
    pass


class ProcessMachineOccupiedError(Exception):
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


class LayoutInvalidError(ValueError):
    """The draft or its sample cannot be rendered. The message is meant to be displayed."""


class LayoutRenderBusyError(Exception):
    pass
