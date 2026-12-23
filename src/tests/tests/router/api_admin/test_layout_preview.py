import json
from io import BytesIO

from fastapi.testclient import TestClient
from PIL import Image

from photobooth.appconfig import appconfig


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


def test_disabled_filter_skipped_in_layout_preview(client_authenticated: TestClient):
    schema = client_authenticated.get("/admin/config/app/schema").json()
    field = schema["properties"]["actions"]["properties"]["image"]["items"]["properties"]["processing"]["properties"]["image_filter"]
    filters = field["ui_schema_extra"]["filter_options"]
    assert "FilterAiRestyler.cartoon" not in filters
    assert "FilterPilgram2.inkwell" in filters
    result = render(client_authenticated, "image", {"image_filter": "FilterAiRestyler.cartoon"})
    assert result.status_code == 200
    assert result.content == render(client_authenticated, "image", {}).content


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
