from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from photobooth.container import container
from photobooth.services.recorder import audio_delay_calibration


def test_needs_login(client: TestClient):
    client.headers = {}

    assert client.get("/admin/audio-delay-calibration").status_code == 401
    assert client.post("/admin/audio-delay-calibration").status_code == 401


def test_info_points_to_the_documentation(client_authenticated: TestClient):
    info = client_authenticated.get("/admin/audio-delay-calibration").json()

    assert info["docs_url"].startswith("https://photobooth-app.org/")
    assert info["seconds"] == audio_delay_calibration.RECORD_SECONDS


def test_records_without_audio_delay_and_removes_the_file(client_authenticated: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    file = tmp_path / "video.mp4"
    calls = []

    def start_recording(video_framerate, with_audio, audio_delay):
        calls.append((with_audio, audio_delay))
        file.write_bytes(b"video")
        return file

    monkeypatch.setattr(audio_delay_calibration, "RECORD_SECONDS", 0)
    monkeypatch.setattr(container.acquisition_service, "start_recording", start_recording)
    monkeypatch.setattr(container.acquisition_service, "stop_recording", lambda: True)
    monkeypatch.setattr(
        audio_delay_calibration, "measure", lambda video: audio_delay_calibration.AudioDelayMeasurement(offset_ms=140, audio_delay=-140)
    )

    response = client_authenticated.post("/admin/audio-delay-calibration")

    assert response.json() == {"reason": None, "offset_ms": 140, "audio_delay": -140}
    assert calls == [(True, 0)]
    assert not file.exists()
    assert not container.processing_service.is_occupied()


def test_without_microphone(client_authenticated: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(audio_delay_calibration, "RECORD_SECONDS", 0)
    monkeypatch.setattr(container.acquisition_service, "start_recording", lambda **kwargs: tmp_path / "video.mp4")
    monkeypatch.setattr(container.acquisition_service, "stop_recording", lambda: False)

    assert client_authenticated.post("/admin/audio-delay-calibration").json()["reason"] == "no_microphone"


def test_not_while_the_booth_is_busy(client_authenticated: TestClient):
    with container.processing_service.reserved():
        assert client_authenticated.post("/admin/audio-delay-calibration").status_code == 409


def test_failed_recording_releases_the_booth(client_authenticated: TestClient, monkeypatch: pytest.MonkeyPatch):
    def start_recording(**kwargs):
        raise RuntimeError("no camera")

    monkeypatch.setattr(container.acquisition_service, "start_recording", start_recording)

    assert client_authenticated.post("/admin/audio-delay-calibration").status_code == 500
    assert not container.processing_service.is_occupied()
