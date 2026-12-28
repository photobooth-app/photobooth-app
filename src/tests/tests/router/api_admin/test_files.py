import io
import os
import shutil
import zipfile
from dataclasses import asdict
from pathlib import Path
from unittest import mock
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from photobooth import RECYCLE_PATH, USERDATA_PATH
from photobooth.routers.api_admin import files
from photobooth.routers.api_admin.files import PathListItem
from tests import ASSETS_PATH


@pytest.fixture(
    params=[
        "/admin/files/list/",
        "/admin/files/list/userdata",
    ]
)
def admin_files_endpoint(request):
    # setup
    yield request.param
    # cleanup


def test_admin_simple_endpoints(client_authenticated: TestClient, admin_files_endpoint):
    response = client_authenticated.get(admin_files_endpoint)
    assert response.status_code == 200


def test_admin_list_exists_but_subfolder_and_subfile_missing_no_exception_reraised(client_authenticated: TestClient):
    error_mock = mock.MagicMock()
    error_mock.side_effect = Exception()

    with patch.object(Path, "as_posix", error_mock):  # makes every object in the list fail so is skipped.
        response = client_authenticated.get("/admin/files/list/")

        assert response.json() == []  # no file, so check for empty
        assert response.status_code == 200  # but still it's okay, because we just skipped files missing due to deleted after process started


def test_admin_file_endpoints(client_authenticated: TestClient):
    open(".testfile", "a").close()
    response = client_authenticated.get("/admin/files/file/.testfile")
    os.remove(".testfile")

    assert response.status_code == 200


def test_admin_list_notexists(client_authenticated: TestClient):
    response = client_authenticated.get("/admin/files/list/.testfile_notexistantdir")
    assert response.status_code == 404

    response = client_authenticated.get("/admin/files/list/.testdir_notexistantdir/")
    assert response.status_code == 404


def test_admin_file_notexists(client_authenticated: TestClient):
    response = client_authenticated.get("/admin/files/file/.testfile_notexistant")
    assert response.status_code == 404


def test_admin_files_traversalchecks(client_authenticated: TestClient):
    response = client_authenticated.get("/admin/files/file/%2e%2e%2ftestfile_notexistant")
    assert response.status_code == 400

    response = client_authenticated.get("/admin/files/list/%2e%2e%2ftestfile_notexistant/")
    assert response.status_code == 400

    response = client_authenticated.post("/admin/files/folder/new", json="/%2e%2e%2ftestfile_notexistant/")
    assert response.status_code == 400


def as_path_item(filepath: str, is_dir: bool = False) -> dict:
    # only filepath needs to be valid for the download functions.
    return asdict(PathListItem(name=Path(filepath).name, filepath=filepath, is_dir=is_dir, size=0))


def download(client: TestClient, url: str):
    # download links are opened by the browser itself, so there is no authorization header.
    assert url.startswith("/api/admin/files/download/")
    return client.get(url.removeprefix("/api"), headers={"Authorization": ""})  # client base_url includes /api already


def test_admin_files_download_zip(client_authenticated: TestClient):
    Path("tmp/zipfolder/sub").mkdir(parents=True, exist_ok=True)
    Path("tmp/zipfolder/sub/a.txt").write_text("content a")
    Path("tmp/zipfile.txt").write_text("content b")

    response = client_authenticated.post("/admin/files/download/zip", json=[as_path_item("tmp/zipfile.txt"), as_path_item("tmp/zipfolder", True)])
    assert response.status_code == 200

    response = download(client_authenticated, response.json()["url"])
    assert response.status_code == 200
    assert response.headers["content-disposition"].startswith("attachment; filename=photobooth_archive_")

    with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
        assert zf.testzip() is None
        assert zf.read("tmp/zipfile.txt") == b"content b"
        assert zf.read("tmp/zipfolder/sub/a.txt") == b"content a"


@pytest.mark.parametrize("endpoint", ["zip", "file"])
@pytest.mark.parametrize("filepath", ["not_existing_file", "../outside_of_cwd"])
def test_admin_files_download_illegal_path(client_authenticated: TestClient, endpoint: str, filepath: str):
    item = as_path_item(filepath)

    response = client_authenticated.post(f"/admin/files/download/{endpoint}", json=[item] if endpoint == "zip" else item)
    assert response.status_code == 400


def test_admin_files_download_file_folder(client_authenticated: TestClient):
    response = client_authenticated.post("/admin/files/download/file", json=as_path_item("log", True))
    assert response.status_code == 404


@pytest.mark.parametrize(
    ("filename", "disposition"),
    [("preview.jpg", "inline"), ("preview.LOG", "inline"), ("page.html", "attachment"), ("image.svg", "attachment")],
)
def test_admin_files_download_file(client_authenticated: TestClient, filename: str, disposition: str):
    Path("tmp").mkdir(exist_ok=True)
    Path("tmp", filename).write_text("content")

    response = client_authenticated.post("/admin/files/download/file", json=as_path_item(f"tmp/{filename}"))
    url = response.json()["url"]

    # a link can be used multiple times until it expires, browsers may request again when saving a preview.
    for _ in range(2):
        response = download(client_authenticated, url)
        assert response.status_code == 200
        assert response.content == b"content"
        assert response.headers["content-disposition"] == f'{disposition}; filename="{filename}"'
        assert response.headers["x-content-type-options"] == "nosniff"


def test_admin_files_download_link_requires_login(client_authenticated: TestClient):
    response = client_authenticated.post("/admin/files/download/zip", json=[], headers={"Authorization": ""})
    assert response.status_code == 401


def test_admin_files_download_link_expires(client_authenticated: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(files, "DOWNLOAD_LINK_TTL_SECONDS", 0)

    response = client_authenticated.post("/admin/files/download/zip", json=[as_path_item("log", True)])
    assert download(client_authenticated, response.json()["url"]).status_code == 404


def test_admin_files_download_unknown_token(client_authenticated: TestClient):
    assert client_authenticated.get("/admin/files/download/unknown").status_code == 404


def test_admin_files_zip_error_aborts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def failing_read_file(path):
        raise OSError("read failed")
        yield

    monkeypatch.setattr(files, "read_file", failing_read_file)
    monkeypatch.chdir(tmp_path)
    Path("a.txt").write_text("content")

    with pytest.raises(OSError, match="read failed"):
        list(files.generate_zipstream([Path("a.txt").resolve()]))


def test_admin_files_upload(client_authenticated: TestClient):
    with open(ASSETS_PATH / "input.jpg", "rb") as f:
        response = client_authenticated.post(
            "/admin/files/file/upload",
            data={"upload_target_folder": "./"},
            files={"uploaded_files": ("testupload_automated.jpg", f, "image/jpeg")},
        )

        assert response.status_code == 201

        try:
            os.unlink("./testupload_automated.jpg")  # fails if file was not created.
        except Exception as exc:
            raise AssertionError("delete failed, so it was not created before.") from exc


def test_admin_files_upload_internalerror(client_authenticated: TestClient):
    error_mock = mock.MagicMock()
    error_mock.side_effect = Exception("mock error")

    with patch.object(shutil, "copyfileobj", error_mock):
        with open(ASSETS_PATH / "input.jpg", "rb") as f:
            response = client_authenticated.post(
                "/admin/files/file/upload",
                data={"upload_target_folder": "./"},
                files={"uploaded_files": ("testupload_automated1.jpg", f, "image/jpeg")},
            )

            # despite mock the file is copied anyways, so we delete it but fail in silence if it
            os.unlink("./testupload_automated1.jpg")  # fails if file was not created.

            assert response.status_code == 500
            assert "detail" in response.json()


@pytest.mark.parametrize("filename", ["../escaped.txt", "../../escaped.txt", "sub/../../escaped.txt"])
def test_admin_files_upload_illegal_filename(client_authenticated: TestClient, filename: str):
    Path("tmp/uploadtarget").mkdir(parents=True, exist_ok=True)
    Path("tmp/uploadtarget/legal.txt").unlink(missing_ok=True)

    response = client_authenticated.post(
        "/admin/files/file/upload",
        data={"upload_target_folder": "tmp/uploadtarget"},
        files=[("uploaded_files", ("legal.txt", b"content")), ("uploaded_files", (filename, b"content"))],
    )

    assert response.status_code == 400
    assert not Path("tmp/escaped.txt").exists()
    assert not Path("escaped.txt").exists()
    assert not Path("tmp/uploadtarget/legal.txt").exists()  # nothing is written if one of the files is illegal


def test_admin_files_upload_fails(client_authenticated: TestClient):
    response = client_authenticated.post(
        "/admin/files/file/upload",
        data={"upload_target_folder": "./"},
        files={},
    )
    assert response.status_code in (400, 422)

    with open(ASSETS_PATH / "input.jpg", "rb") as f:
        response = client_authenticated.post(
            "/admin/files/file/upload",
            data={"upload_target_folder": "./nonexistantfoldertouploadto_automated"},
            files={"uploaded_files": ("testupload_automated.jpg", f, "image/jpeg")},
        )
        assert response.status_code in (400, 422)


def test_admin_files_new_folder_empty(client_authenticated: TestClient):
    # make up a list - only filepath needs to be valid for this function.
    response = client_authenticated.post("/admin/files/folder/new", json="")
    assert response.status_code == 400


def test_admin_files_new_folder(client_authenticated: TestClient):
    # make up a list - only filepath needs to be valid for this function.

    new_folder_name = "testfolder_automated_testing"
    new_path = Path(USERDATA_PATH, new_folder_name)

    try:
        os.rmdir(new_path)
    except FileNotFoundError:
        pass  # ignore

    response = client_authenticated.post("/admin/files/folder/new", json=new_path.as_posix())
    assert response.status_code == 201

    response = client_authenticated.post("/admin/files/folder/new", json=new_path.as_posix())
    assert response.status_code == 409  # already exists

    try:
        os.rmdir(new_path)  # fails if dir was not created.
    except Exception as exc:
        raise AssertionError("delete failed, so it was not created before.") from exc


def test_admin_files_delete(client_authenticated: TestClient):
    # create tmp data to delete
    os.makedirs("tmp/test/test/test", exist_ok=True)
    open("./tmp/test/testfile", "a").close()

    selected_files = [
        asdict(PathListItem(name="testfile", filepath="./tmp/test/testfile", is_dir=False, size=0)),  # file
        asdict(PathListItem(name="test", filepath="./tmp/test", is_dir=True, size=0)),  # dir, both types are tested
    ]

    response = client_authenticated.post("/admin/files/delete", json=selected_files)
    assert response.status_code == 204


def make_link(target: Path, link: Path):
    try:
        os.symlink(target.resolve(), link, target_is_directory=target.is_dir())
    except OSError as exc:
        pytest.skip(f"cannot create symlinks on this system: {exc}")


@pytest.mark.parametrize("selected", ["tmp/linktest/folder", "tmp/linktest/folder/link"])
def test_admin_files_delete_does_not_follow_links(client_authenticated: TestClient, selected: str):
    shutil.rmtree("tmp/linktest", ignore_errors=True)
    Path("tmp/linktest/target").mkdir(parents=True)
    Path("tmp/linktest/target/keep.txt").write_text("keep")
    Path("tmp/linktest/folder").mkdir()
    make_link(Path("tmp/linktest/target"), Path("tmp/linktest/folder/link"))

    response = client_authenticated.post("/admin/files/delete", json=[as_path_item(selected, True)])

    assert response.status_code == 204
    assert not os.path.lexists(selected)
    assert not os.path.lexists("tmp/linktest/folder/link")
    assert Path("tmp/linktest/target/keep.txt").read_text() == "keep"


def test_admin_files_delete_illegal_path(client_authenticated: TestClient):
    response = client_authenticated.post("/admin/files/delete", json=[as_path_item("../outside_of_cwd")])
    assert response.status_code == 400


def test_admin_files_clearrecycle(client_authenticated: TestClient):
    testfile = Path(RECYCLE_PATH, "testfile.test")
    error_mock = mock.MagicMock()
    error_mock.side_effect = Exception()
    open(testfile, "a").close()

    with patch.object(os, "remove", error_mock):
        response = client_authenticated.get("/admin/files/clearrecycledir")
        assert response.status_code == 500

    # and the unpatched function deletes actually:
    response = client_authenticated.get("/admin/files/clearrecycledir")
    assert response.status_code == 204

    assert not testfile.exists()
