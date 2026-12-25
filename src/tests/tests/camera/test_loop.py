"""The signal handler stopping the app runs on the thread it interrupts, also in the middle of a call into the camera loop."""

import asyncio
import threading
from concurrent.futures import Future
from unittest.mock import patch

import pytest

from photobooth.services.camera.loop import CameraLoop
from photobooth.utils.exceptions import BackendNotRunning


def _run_bounded(function) -> list[BaseException]:
    """run in a thread of its own, so a deadlock fails the test instead of stopping the test run"""
    errors: list[BaseException] = []

    def run():
        try:
            function()
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(10)
    assert not thread.is_alive(), "deadlock"

    return errors


@pytest.mark.parametrize("stopped", ["before the call is scheduled", "after the loop accepted the call", "once the call is scheduled"])
def test_stop_from_a_signal_handler_while_submitting(stopped: str):
    camera_loop = CameraLoop()
    schedule = asyncio.run_coroutine_threadsafe
    interrupted = False
    results: list[Future] = []

    def interrupt(coro, loop):
        nonlocal interrupted
        if interrupted:  # the calls of close() itself
            return schedule(coro, loop)
        interrupted = True

        if stopped == "once the call is scheduled":
            future = schedule(coro, loop)
            camera_loop.close()
            return future

        camera_loop.close()

        if stopped == "after the loop accepted the call":
            return Future()  # as the loop is closed already, nothing ever resolves it

        return schedule(coro, loop)

    with patch("asyncio.run_coroutine_threadsafe", interrupt):
        errors = _run_bounded(lambda: results.append(camera_loop.submit(asyncio.sleep(0))))

    if stopped == "once the call is scheduled":  # the loop finishes all calls before it stops
        assert not errors
        assert results[0].result(0) is None
    else:
        assert [type(error) for error in errors] == [BackendNotRunning]


def test_stop_from_a_signal_handler_while_calling_soon():
    camera_loop = CameraLoop()
    call_soon = camera_loop.loop.call_soon_threadsafe
    interrupted = False

    def interrupt(function, *args):
        nonlocal interrupted
        if interrupted:
            return call_soon(function, *args)
        interrupted = True

        camera_loop.close()
        return call_soon(function, *args)

    with patch.object(camera_loop.loop, "call_soon_threadsafe", interrupt):
        errors = _run_bounded(lambda: camera_loop.call_soon(lambda: None))

    assert not errors  # ignored, like calls after the loop is closed
