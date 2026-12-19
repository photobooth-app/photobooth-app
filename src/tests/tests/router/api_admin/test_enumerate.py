import logging
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from photobooth.routers.api_admin import enumerate as api

logger = logging.getLogger(name=None)


def test_admin_enumerate_serialports(client_authenticated: TestClient):
    response = client_authenticated.get("/admin/enumerate/serialports")
    assert response.status_code == 200
    assert len(response.json()) >= 0


def test_admin_enumerate_usbcameras(client_authenticated: TestClient):
    response = client_authenticated.get("/admin/enumerate/usbcameras")
    assert response.status_code == 200
    assert len(response.json()) >= 0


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
