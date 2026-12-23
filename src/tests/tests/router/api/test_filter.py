import io
import logging
from unittest import mock
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from PIL import Image

import photobooth.routers.api.filter
import photobooth.services
import photobooth.services.mediaprocessing.steps.image
from photobooth.container import container
from photobooth.plugins import pm
from photobooth.services.config.groups.actions import SingleImageProcessing

from ...util import is_same

logger = logging.getLogger(name=None)


def test_get_avail_filter(client: TestClient):
    response = client.get("/filter/")

    assert response.is_success


def test_ai_filter_toggle_updates_gallery_and_editor(client: TestClient, monkeypatch):
    plugin = pm.get_plugin("photobooth.plugins.filter_ai_restyler.filter_ai_restyler")
    assert plugin is not None
    item = container.mediacollection_service.get_item_latest()
    style = "FilterAiRestyler.cartoon"
    url = f"/filter/{item.id}?filter={style}"

    def options():
        return SingleImageProcessing.model_json_schema()["properties"]["image_filter"]["ui_schema_extra"]["filter_options"]

    monkeypatch.setattr(plugin._config.common, "enabled", True)
    assert style in options()
    assert style in client.get("/filter/").json()
    assert client.get(url).status_code == 200
    monkeypatch.setattr(plugin._config.common, "enabled", False)
    assert style not in options()
    assert style not in client.get("/filter/").json()
    assert client.get(url).status_code == 406
    assert client.patch(url).status_code == 406
    assert container.mediacollection_service.get_item(item.id).revision == item.revision


def test_get_avail_filter_err(client: TestClient):
    # https://docs.python.org/3/library/unittest.mock.html#where-to-patch
    with patch.object(photobooth.routers.api.filter, "get_plugin_userselectable_filters", side_effect=RuntimeError("mock")):
        response = client.get("/filter/")

        assert response.status_code == 500


def test_preview_filter_original(client: TestClient):
    # get the newest mediaitem
    mediaitem = container.mediacollection_service.get_item_latest()

    response = client.get(f"/filter/{mediaitem.id}?filter=original")

    assert response.status_code == 200

    try:
        with Image.open(io.BytesIO(response.content)) as img:
            img.verify()
    except Exception as exc:
        raise AssertionError(f"preview filter did not return valid image bytes, {exc}") from exc


def test_preview_filter_1977(client: TestClient):
    # get the newest mediaitem
    mediaitem = container.mediacollection_service.get_item_latest()

    response = client.get(f"/filter/{mediaitem.id}?filter=FilterPilgram2._1977")

    assert response.status_code == 200

    try:
        with Image.open(io.BytesIO(response.content)) as img:
            img.verify()
    except Exception as exc:
        raise AssertionError(f"preview filter did not return valid image bytes, {exc}") from exc


def test_preview_filter_nonexistentitem(client: TestClient):
    response = client.get(f"/filter/{uuid4()}?filter=original")

    assert response.status_code == 404


def test_preview_otherexception(client: TestClient):
    error_mock = mock.MagicMock()
    error_mock.side_effect = Exception("mock error")

    mediaitem = container.mediacollection_service.get_item_latest()

    # https://docs.python.org/3/library/unittest.mock.html#where-to-patch
    with patch.object(photobooth.routers.api.filter, "process_image_inner", error_mock):
        response = client.get(f"/filter/{mediaitem.id}?filter=original")

    assert response.status_code == 500


def test_preview_filter_nonexistentfilter(client: TestClient):
    # get the newest mediaitem
    mediaitem = container.mediacollection_service.get_item_latest()

    response = client.get(f"/filter/{mediaitem.id}?filter=FilterPilgram2.theresnofilterlikethis")

    assert response.status_code == 406


def test_apply_filter_nonexistentfilter(client: TestClient):
    # get the newest mediaitem
    mediaitem = container.mediacollection_service.get_item_latest()

    response = client.patch(f"/filter/{mediaitem.id}?filter=FilterPilgram2.theresnofilterlikethis")

    assert response.status_code == 406


def test_apply_filter(client: TestClient):
    # get the newest mediaitem
    mediaitem = container.mediacollection_service.get_item_latest()

    image_before = Image.open(mediaitem.processed)
    image_before.load()  # force load (open is lazy!)

    response = client.patch(f"/filter/{mediaitem.id}?filter=FilterPilgram2._1977")

    assert response.status_code == 200

    if is_same(image_before, Image.open(mediaitem.processed)):
        raise AssertionError("img data before and after same. filter was not applied!")


def test_filter_rejects_item_without_captured_original(client: TestClient):
    from pathlib import Path

    from photobooth import PATH_PROCESSED
    from photobooth.database.models import Mediaitem
    from tests.tests.util import get_jpeg

    collage_path = Path(PATH_PROCESSED, f"test_collage_{uuid4().hex}.jpg")
    collage_path.write_bytes(get_jpeg((200, 150)).getvalue())
    collage_item = Mediaitem(
        job_identifier=uuid4(),
        media_type="collage",
        captured_original=None,
        processed=collage_path,
        pipeline_config={},
        show_in_gallery=True,
    )
    container.mediacollection_service.add_item(collage_item)
    try:
        preview_resp = client.get(f"/filter/{collage_item.id}?filter=original")
        assert preview_resp.status_code == 406

        apply_resp = client.patch(f"/filter/{collage_item.id}?filter=original")
        assert apply_resp.status_code == 406
    finally:
        container.mediacollection_service.delete_item(collage_item)
