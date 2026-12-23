import json
from io import BytesIO
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from photobooth.appconfig import appconfig
from photobooth.container import container


def render(client: TestClient, kind: str, draft: dict):
    sample = BytesIO()
    Image.new("RGB", (120, 80), "red").save(sample, "JPEG")
    return client.post(
        f"/admin/layout-preview/{kind}",
        data={"draft": json.dumps(draft)},
        files={"samples": ("capture.jpg", sample.getvalue(), "image/jpeg")},
    )


def test_image_preview(client_authenticated: TestClient):
    result = render(client_authenticated, "image", {})
    assert result.status_code == 200, result.text
    assert result.headers["cache-control"] == "no-store"
    with Image.open(BytesIO(result.content)) as image:
        assert image.format == "JPEG"
        assert image.size == (120, 80)


def test_collage_reuses_sample(client_authenticated: TestClient):
    draft = {
        "canvas_width": 200,
        "canvas_height": 100,
        "merge_definition": [{"pos_x": x, "pos_y": 0, "width": 100, "height": 100} for x in (0, 100)],
    }
    result = render(client_authenticated, "collage", draft)
    assert result.status_code == 200, result.text
    with Image.open(BytesIO(result.content)) as image:
        assert image.size == (200, 100)
        for x in (50, 150):
            pixel = image.getpixel((x, 50))
            assert isinstance(pixel, tuple)
            red, green, blue = pixel
            assert red > 240 and green < 10 and blue < 10


def test_invalid_layout(client_authenticated: TestClient):
    assert render(client_authenticated, "image", {"img_frame": {"enable": True}}).status_code == 422
    assert render(client_authenticated, "collage", {"merge_definition": []}).status_code == 422
    assert render(client_authenticated, "image", {"img_background_file": __file__}).status_code == 422


def test_local_filter_changes_pixels(client_authenticated: TestClient):
    result = render(client_authenticated, "image", {"image_filter": "FilterPilgram2.inkwell"})
    assert result.status_code == 200, result.text
    with Image.open(BytesIO(result.content)) as image:
        channels = image.getpixel((60, 40))
        assert isinstance(channels, tuple)
        assert max(channels) - min(channels) < 10


def test_disabled_filter_unavailable(client_authenticated: TestClient):
    schema = client_authenticated.get("/admin/config/app/schema").json()
    filters = schema["$defs"]["PluginFilters"]["enum"]
    assert "FilterAiRestyler.cartoon" not in filters
    assert "FilterPilgram2.inkwell" in filters
    with patch("photobooth.services.action_editor._render") as process:
        result = render(client_authenticated, "image", {"image_filter": "FilterAiRestyler.cartoon"})
        assert result.status_code == 422
        process.assert_not_called()


def test_preview_with_packaged_assets(client_authenticated: TestClient):
    draft = appconfig.actions.collage[0].processing.model_dump(mode="json")
    draft["capture_remove_background"] = False  # Avoid loading an AI model in the test.
    result = render(client_authenticated, "collage", draft)
    assert result.status_code == 200, result.text
    with Image.open(BytesIO(result.content)) as image:
        assert image.size == (draft["canvas_width"], draft["canvas_height"])


def test_image_preview_with_packaged_frame(client_authenticated: TestClient):
    draft = appconfig.actions.image[0].processing.model_dump(mode="json")
    draft["remove_background"] = False
    result = render(client_authenticated, "image", draft)
    assert result.status_code == 200, result.text
    with Image.open(BytesIO(result.content)) as image, Image.open(draft["img_frame"]["image"]) as frame:
        assert image.size == frame.size


def test_test_shoot(client_authenticated: TestClient):
    url = "/admin/layout-preview/image/test-shoot"
    items = container.mediacollection_service.count()
    response = client_authenticated.post(url, data={"draft": "{}", "countdown": "0.1"})
    assert response.status_code == 200, response.text
    with Image.open(BytesIO(response.content)) as image:
        assert image.format == "JPEG"
    assert container.mediacollection_service.count() == items

    assert client_authenticated.post(url, data={"draft": "{}", "countdown": "21"}).status_code == 422


def test_test_shoot_requires_authentication(client: TestClient):
    response = client.post("/admin/layout-preview/image/test-shoot", data={"draft": "{}"}, headers={"Authorization": ""})
    assert response.status_code == 401
