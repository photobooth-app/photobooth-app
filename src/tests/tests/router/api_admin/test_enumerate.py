import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import get_args
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from photobooth.routers.api_admin import enumerate as api
from photobooth.services import backends
from photobooth.services.camera.driver import DiscoveredCamera
from photobooth.services.config.groups.cameras import BackendsPlatform, BaseModelCamera

logger = logging.getLogger(name=None)


def test_admin_enumerate_serialports(client_authenticated: TestClient):
    response = client_authenticated.get("/admin/enumerate/serialports")
    assert response.status_code == 200
    assert len(response.json()) >= 0


@pytest.mark.parametrize("backend", get_args(BackendsPlatform))
def test_cameras_of_every_backend(backend: type[BaseModelCamera], client_authenticated: TestClient):
    backend_type = backend.model_fields["backend_type"].default
    url = f"/admin/enumerate/cameras/{backend_type}"

    # nothing to find is fine, and so are libraries that are not installed
    response = client_authenticated.get(url)
    assert response.status_code == 200
    assert all(camera.keys() == {"value", "label"} for camera in response.json())

    # the settings suggest the cameras of their own backend
    suggested = [field["list_api"] for field in backend.model_json_schema()["properties"].values() if "list_api" in field]
    assert all(suggestion == f"/api{url}" for suggestion in suggested)


def test_cameras_are_suggested_with_a_name(client_authenticated: TestClient, monkeypatch: pytest.MonkeyPatch):
    driver = MagicMock()
    driver.discover.return_value = [DiscoveredCamera(value="/dev/v4l/by-id/usb-1", label="Webcam (/dev/video0)")]
    monkeypatch.setattr(backends, "load_driver", lambda backend_type: driver)

    response = client_authenticated.get("/admin/enumerate/cameras/WebcamPyav")

    assert response.json() == [{"value": "/dev/v4l/by-id/usb-1", "label": "Webcam (/dev/video0)"}]


@pytest.mark.parametrize("error", [ImportError("not installed"), RuntimeError("bus error")])
def test_failing_search_suggests_nothing(error: Exception, client_authenticated: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(backends, "load_driver", MagicMock(side_effect=error))

    response = client_authenticated.get("/admin/enumerate/cameras/WebcamPyav")

    assert response.status_code == 200
    assert response.json() == []


def test_cameras_of_unknown_backend(client_authenticated: TestClient):
    assert client_authenticated.get("/admin/enumerate/cameras/encoder").status_code == 404


def test_admin_enumerate_files(client_authenticated: TestClient):
    response = client_authenticated.get("/admin/enumerate/userfiles?q=.")
    assert response.status_code == 200
    assert len(response.json()) > 1


def test_image_and_font_suggestions(client_authenticated: TestClient, monkeypatch):
    with TemporaryDirectory(dir=".") as root:
        monkeypatch.setattr(api, "USERDATA_PATH", f"{root}/")
        folder = Path(root).resolve().relative_to(Path.cwd()) / "nested"
        folder.mkdir()
        images = [
            "a.JPG",
            "b.jpeg",
            "c.PnG",
            "d.webp",
            "e.gif",
            "f.avif",
            "g.bmp",
            "h.tif",
            "i.tiff",
            "j.apng",
            "k.jfif",
            "l.SVG",
            "m.jp2",
            "n.j2k",
            "o.jpc",
            "p.jpf",
            "q.jpx",
            "r.j2c",
        ]
        fonts = ["a.TTF", "b.otf", "c.Ttc", "d.otc"]
        others = ["font.ttf.txt", "flow.json", "a.jpg.txt", "clip.mpeg", "logo.ico", "layer.psd", "raw.qoi", "doc.eps"]
        for name in images + fonts + others:
            (folder / name).touch()

        url = "/admin/enumerate/userfiles"
        assert client_authenticated.get(url + "/images?q=").json() == [str(folder / name) for name in images]
        assert client_authenticated.get(url + "/images?q=jpeg").json() == [str(folder / "b.jpeg")]
        assert client_authenticated.get(url + "/fonts?q=").json() == [str(folder / name) for name in fonts]
        assert client_authenticated.get(url + "/fonts?q=otf").json() == [str(folder / "b.otf")]
        assert len(client_authenticated.get(url).json()) == len(images + fonts + others)
