import logging
import sys
import time
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock, patch

import av
import pytest
from PIL import Image

from photobooth.appconfig import appconfig
from photobooth.container import Container, container
from photobooth.services.backends.encoder import audio
from photobooth.services.processing import ACTION_TO_MODEL, ProcessingMachine, ProcessingService
from photobooth.utils.exceptions import ProcessMachineOccupiedError

from ..util import FakeSounddevice, block_until_device_is_running, video_duration

logger = logging.getLogger(name=None)


# need fixture on module scope otherwise tests fail because GPIO lib gets messed up
@pytest.fixture(scope="module")
def _container() -> Generator[Container, None, None]:
    container.reload()

    # ensure video backend is running, otherwise tests can fail on slower devices like rpi4
    block_until_device_is_running(container.acquisition_service.get_camera(appconfig.cameras.backend_video_id))

    yield container
    container.stop()


def wait_for_user_input_requested():
    if not container.processing_service._external_cmd_required.wait(timeout=5):
        raise RuntimeError("waiting for user input not within timeout")


def test_parallel_triggers_only_start_one_job():
    service = ProcessingService(Mock(), Mock(), Mock())
    action_id = appconfig.actions.image[0].id
    constructing = Event()
    resume = Event()
    processing = Event()
    finish = Event()
    model = Mock()
    machine = model._status_sm
    machine.configuration = [ProcessingMachine.start]

    def build_model(**kwargs):
        constructing.set()
        assert resume.wait(timeout=5)
        return model

    def advance(event):
        processing.set()
        assert finish.wait(timeout=5)
        machine.configuration = [ProcessingMachine.finished]

    machine.send.side_effect = advance
    factory = Mock(side_effect=build_model)
    with patch.dict(ACTION_TO_MODEL, image=factory), ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(service.trigger_action, action_id)
        try:
            assert constructing.wait(timeout=5)
            assert service.is_occupied()
            with pytest.raises(ProcessMachineOccupiedError):
                service.trigger_action(action_id)
            resume.set()
            first.result(timeout=5)
            assert processing.wait(timeout=5)
            with pytest.raises(ProcessMachineOccupiedError):
                service.trigger_action(action_id)
        finally:
            resume.set()
            finish.set()

        service.wait_until_job_finished()
        factory.assert_called_once()
        machine.send.assert_called_once_with("next")
        assert not service.is_occupied()


def test_failed_worker_start_releases_capture():
    service = ProcessingService(Mock(), Mock(), Mock())
    with patch("photobooth.services.processing.Thread.start", side_effect=RuntimeError("cannot start thread")):
        with pytest.raises(RuntimeError, match="cannot start thread"):
            service.trigger_action(appconfig.actions.image[0].id)

    assert not service.is_occupied()
    assert service._workflow_jobmodel is None
    assert service._process_thread is None


def test_capture(_container: Container):
    """this function processes single images (in contrast to collages or videos)"""

    action_id = appconfig.actions.image[0].id
    container.information_service.stats_counter_reset(action_id)
    container.processing_service.trigger_action(action_id)
    stats = container.information_service._gather_stats_counter()
    assert [(row.action_type, row.count) for row in stats if row.action_id == action_id] == [("image", 1)]

    assert _container.processing_service._workflow_jobmodel is not None

    _container.processing_service.wait_until_job_finished()

    assert _container.processing_service._workflow_jobmodel is None

    phase2_item = _container.mediacollection_service.get_item_latest()
    assert phase2_item.processed.suffix.lower() == ".jpg"

    with Image.open(phase2_item.processed, formats=["JPEG"]) as img:
        img.verify()


def test_capture_zero_countdown(_container: Container):
    """this function processes single images (in contrast to collages or videos)"""
    appconfig.actions.image[0].jobcontrol.countdown_capture = 0

    _container.processing_service.trigger_action(appconfig.actions.image[0].id)

    assert _container.processing_service._workflow_jobmodel is not None

    _container.processing_service.wait_until_job_finished()

    assert _container.processing_service._workflow_jobmodel is None


def test_collage_auto_approval(_container: Container):
    appconfig.actions.collage[0].jobcontrol.ask_approval_each_capture = False

    _container.processing_service.trigger_action(appconfig.actions.collage[0].id)

    assert _container.processing_service._workflow_jobmodel is not None

    _container.processing_service.wait_until_job_finished()

    assert _container.processing_service._workflow_jobmodel is None

    phase2_item = _container.mediacollection_service.get_item_latest()
    assert phase2_item.processed.suffix.lower() == ".jpg"

    with Image.open(phase2_item.processed, formats=["JPEG"]) as img:
        img.verify()


def test_collage_manual_approval(_container: Container):
    before_count = _container.mediacollection_service.count()
    correct_after_count = before_count + 3  # there are 2 captures plus final collage, one image is rejected, that shall be deleted again

    appconfig.actions.collage[0].jobcontrol.ask_approval_each_capture = True

    # starts in separate thread
    _container.processing_service.trigger_action(appconfig.actions.collage[0].id)

    # observer that is used to confirm the captures.
    assert _container.processing_service._workflow_jobmodel is not None  # statemachine was created after trigger_action
    wait_for_user_input_requested()
    _container.processing_service.continue_process()
    wait_for_user_input_requested()
    _container.processing_service.reject_capture()
    wait_for_user_input_requested()
    _container.processing_service.continue_process()

    _container.processing_service.wait_until_job_finished()

    assert _container.processing_service._workflow_jobmodel is None

    assert correct_after_count == _container.mediacollection_service.count()


def test_collage_manual_abort(_container: Container):
    before_count = _container.mediacollection_service.count()
    correct_after_count = before_count  # there is one capture made but then abort. should have 0 items added

    appconfig.actions.collage[0].jobcontrol.ask_approval_each_capture = True

    _container.processing_service.trigger_action(appconfig.actions.collage[0].id)

    assert _container.processing_service._workflow_jobmodel is not None

    wait_for_user_input_requested()
    _container.processing_service.continue_process()
    wait_for_user_input_requested()
    _container.processing_service.reject_capture()
    wait_for_user_input_requested()
    _container.processing_service.abort_process()

    _container.processing_service.wait_until_job_finished()

    assert _container.processing_service._workflow_jobmodel is None

    assert correct_after_count == _container.mediacollection_service.count()


def test_animation(_container: Container):
    _container.processing_service.trigger_action(appconfig.actions.animation[0].id)

    assert _container.processing_service._workflow_jobmodel is not None

    _container.processing_service.wait_until_job_finished()

    assert _container.processing_service._workflow_jobmodel is None

    phase2_item = _container.mediacollection_service.get_item_latest()
    assert phase2_item.processed.suffix.lower() in (".gif", ".avif", ".webp")

    with Image.open(phase2_item.processed, formats=["GIF", "AVIF", "WEBP"]) as img:
        img.verify()


def test_video(_container: Container):
    number_of_images_before = _container.mediacollection_service.count()

    _container.processing_service.trigger_action(appconfig.actions.video[0].id)
    assert _container.processing_service._workflow_jobmodel is not None
    _container.processing_service.wait_until_job_finished()

    assert _container.processing_service._workflow_jobmodel is None

    assert _container.mediacollection_service.count() == number_of_images_before + 1

    video_item = _container.mediacollection_service.get_item_latest()
    assert video_item.processed.suffix.lower() == ".mp4"

    # boomerang reverses video so double length
    desired_video_duration = float(appconfig.actions.video[0].processing.video_duration)
    out_dur = video_duration(video_item.processed)
    logger.info(f"{round(out_dur, 1)}")

    if appconfig.actions.video[0].processing.boomerang:
        desired_video_duration *= 2.0
        desired_video_duration /= appconfig.actions.video[0].processing.boomerang_speed

    # ensure written video is about in tolerance duration
    assert out_dur == pytest.approx(desired_video_duration, abs=0.5)
    assert not _container.processing_service.is_user_input_requested()


def test_video_with_audio(_container: Container, monkeypatch: pytest.MonkeyPatch):
    sounddevice = FakeSounddevice()
    monkeypatch.setitem(sys.modules, "sounddevice", sounddevice)
    monkeypatch.setattr(audio, "_default_source_is_a_microphone", lambda: True)
    monkeypatch.setattr(appconfig.actions.video[0].processing, "record_audio", True)
    monkeypatch.setattr(appconfig.actions.video[0].processing, "boomerang", False)

    _container.processing_service.trigger_action(appconfig.actions.video[0].id)
    _container.processing_service.wait_until_job_finished()

    video_item = _container.mediacollection_service.get_item_latest()
    assert video_item.has_audio is True
    with av.open(video_item.processed) as video:
        assert video.streams.audio
    assert len(sounddevice.streams) == 1  # opened during the countdown, used for the recording
    assert sounddevice.streams[0].closed.wait(2)


def test_request_user_input_timeout_clears_flag(_container: Container):
    event = _container.processing_service._request_user_input(timeout=0.05)

    assert event == "next"
    assert not _container.processing_service.is_user_input_requested()
    with pytest.raises(RuntimeError, match="currently no user input is requested"):
        _container.processing_service.continue_process()


def test_video_stop_early(_container: Container):
    _container.processing_service.trigger_action(appconfig.actions.video[0].id)

    assert _container.processing_service._workflow_jobmodel is not None
    number_of_images_before = _container.mediacollection_service.count()

    # recording active, wait 1 secs before stopping.
    desired_video_duration = 1.0
    time.sleep(desired_video_duration)
    _container.processing_service.continue_process()
    _container.processing_service.wait_until_job_finished()

    assert _container.processing_service._workflow_jobmodel is None

    assert _container.mediacollection_service.count() == number_of_images_before + 1

    video_item = _container.mediacollection_service.get_item_latest()
    assert video_item.processed.suffix.lower() == ".mp4"

    # ensure written video is about in tolerance duration
    video_duration_seconds = video_duration(video_item.processed)
    logger.info(f"{round(video_duration_seconds, 1)}")

    # boomerang reverses video so double length
    if appconfig.actions.video[0].processing.boomerang:
        desired_video_duration *= 2.0
        desired_video_duration /= appconfig.actions.video[0].processing.boomerang_speed
    assert video_duration_seconds == pytest.approx(desired_video_duration, abs=0.5)


def test_video_abort_deletes_temp_recording(_container: Container):
    number_of_images_before = _container.mediacollection_service.count()
    _container.processing_service.trigger_action(appconfig.actions.video[0].id)

    wait_for_user_input_requested()
    jobmodel = _container.processing_service._workflow_jobmodel
    assert jobmodel is not None
    recorded_path = jobmodel._capture_sets[0].captures[0].filepath

    _container.processing_service.abort_process()
    _container.processing_service.wait_until_job_finished()

    assert _container.processing_service._workflow_jobmodel is None
    assert _container.mediacollection_service.count() == number_of_images_before
    assert not recorded_path.exists()


def test_stop_during_countdown_aborts_job(_container: Container, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(appconfig.actions.image[0].jobcontrol, "countdown_capture", 20)
    number_of_images_before = _container.mediacollection_service.count()
    service = _container.processing_service

    service.trigger_action(appconfig.actions.image[0].id)
    time.sleep(0.5)  # countdown running

    try:
        start = time.monotonic()
        service.stop()

        assert time.monotonic() - start < 5
        assert not service.is_occupied()
        assert _container.mediacollection_service.count() == number_of_images_before
    finally:
        service.start()


def test_stop_during_approval_aborts_job_and_removes_captures(_container: Container, monkeypatch: pytest.MonkeyPatch):
    action = appconfig.actions.collage[0]
    monkeypatch.setattr(action.jobcontrol, "ask_approval_each_capture", True)
    monkeypatch.setattr(action.jobcontrol, "approve_autoconfirm_timeout", 20)
    number_of_images_before = _container.mediacollection_service.count()
    service = _container.processing_service

    service.trigger_action(action.id)
    wait_for_user_input_requested()
    jobmodel = service._workflow_jobmodel
    assert jobmodel is not None
    captured_path = jobmodel._capture_sets[0].captures[0].filepath

    try:
        service.stop()

        assert not service.is_occupied()
        assert not captured_path.exists()
        assert _container.mediacollection_service.count() == number_of_images_before
    finally:
        service.start()


def test_stop_while_recording_aborts_video(_container: Container, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(appconfig.actions.video[0].processing, "video_duration", 20)
    number_of_images_before = _container.mediacollection_service.count()
    service = _container.processing_service

    service.trigger_action(appconfig.actions.video[0].id)
    wait_for_user_input_requested()
    jobmodel = service._workflow_jobmodel
    assert jobmodel is not None
    recorded_path = jobmodel._capture_sets[0].captures[0].filepath

    try:
        service.stop()

        assert not service.is_occupied()
        assert not recorded_path.exists()
        assert _container.mediacollection_service.count() == number_of_images_before
    finally:
        service.start()


def test_video_fails_if_camera_is_lost_while_recording(_container: Container, monkeypatch: pytest.MonkeyPatch):
    number_of_images_before = _container.mediacollection_service.count()
    recorder = _container.acquisition_service._recorder
    assert recorder
    next_frame = recorder._next_frame
    lost_at = None

    def camera_lost_shortly_after_start(after: int | None):
        nonlocal lost_at
        lost_at = lost_at or time.monotonic() + 0.3
        if time.monotonic() < lost_at:
            return next_frame(after)

        time.sleep(0.1)
        raise TimeoutError("camera lost")

    monkeypatch.setattr(recorder, "_next_frame", camera_lost_shortly_after_start)

    _container.processing_service.trigger_action(appconfig.actions.video[0].id)
    wait_for_user_input_requested()
    jobmodel = _container.processing_service._workflow_jobmodel
    assert jobmodel is not None
    recorded_path = jobmodel._capture_sets[0].captures[0].filepath

    _container.processing_service.wait_until_job_finished()

    assert _container.mediacollection_service.count() == number_of_images_before
    assert not recorded_path.exists()
    assert not _container.processing_service.is_occupied()


def test_multicamera(_container: Container):
    fileformat_should = appconfig.mediaprocessing.fileformat_multicamera
    number_of_images_before = _container.mediacollection_service.count()

    _container.processing_service.trigger_action(appconfig.actions.multicamera[0].id)

    assert _container.processing_service._workflow_jobmodel is not None

    _container.processing_service.wait_until_job_finished()

    assert _container.processing_service._workflow_jobmodel is None

    assert _container.mediacollection_service.count() == number_of_images_before + 5

    phase2_item = _container.mediacollection_service.get_item_latest()
    assert phase2_item.processed.suffix.lower() == f".{fileformat_should}"

    # ensure written video is about in tolerance duration
    if fileformat_should == "mp4":
        video_duration_seconds = abs(round(video_duration(phase2_item.processed), 1))
        assert video_duration_seconds > 0.1
    else:
        with Image.open(phase2_item.processed, formats=["GIF", "AVIF", "WEBP"]) as img:
            img.verify()


def test_move_capture_to_original_handles_cross_device_link(tmp_path, monkeypatch: pytest.MonkeyPatch):
    import errno
    import os
    from pathlib import Path
    from unittest.mock import MagicMock

    from photobooth import PATH_CAMERA_ORIGINAL
    from photobooth.services.processor.image import JobModelImage

    src = tmp_path / "capture.jpg"
    src.write_bytes(b"jpeg-bytes")

    def raise_exdev(s, d):
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    monkeypatch.setattr(os, "rename", raise_exdev)
    job = JobModelImage(appconfig.actions.image[0], MagicMock())
    moved: Path | None = None
    try:
        moved = job._move_capture_to_original(src, show_in_gallery=False)

        assert not src.exists()
        assert moved.is_file()
        assert moved.parent == Path(PATH_CAMERA_ORIGINAL)
        assert moved.name.endswith("_hidden.jpg")
        assert moved.read_bytes() == b"jpeg-bytes"
    finally:
        if moved is not None:
            moved.unlink(missing_ok=True)


def test_video_on_enter_completed_handles_cross_device_link(tmp_path, monkeypatch: pytest.MonkeyPatch):
    import errno
    import os
    from pathlib import Path
    from unittest.mock import MagicMock

    from photobooth import PATH_CAMERA_ORIGINAL
    from photobooth.services.processor import video as video_module
    from photobooth.services.processor.models import Capture, CaptureSet
    from photobooth.services.processor.video import JobModelVideo

    src = tmp_path / "recording.mp4"
    src.write_bytes(b"mp4-bytes")

    def raise_exdev(s, d):
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    def fake_process_video(captured_original: Path, mediaitem):
        mediaitem.processed.parent.mkdir(parents=True, exist_ok=True)
        mediaitem.processed.write_bytes(captured_original.read_bytes())

    monkeypatch.setattr(os, "rename", raise_exdev)
    monkeypatch.setattr(video_module, "process_video", fake_process_video)

    job = JobModelVideo(appconfig.actions.video[0], MagicMock())
    job._capture_sets = [CaptureSet([Capture(src)])]
    try:
        job.on_enter_completed()

        assert not src.exists()
        assert job._result_mediaitems is not None
        assert len(job._result_mediaitems) == 1
        item = job._result_mediaitems[0]
        assert item.captured_original is not None
        assert item.captured_original.is_file()
        assert item.captured_original.parent == Path(PATH_CAMERA_ORIGINAL)
        assert item.captured_original.read_bytes() == b"mp4-bytes"
        assert item.processed.is_file()
    finally:
        for item in job._result_mediaitems or []:
            if item.captured_original is not None:
                item.captured_original.unlink(missing_ok=True)
            item.processed.unlink(missing_ok=True)
