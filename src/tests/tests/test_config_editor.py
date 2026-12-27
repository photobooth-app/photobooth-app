import json

import pytest
from pydantic import ValidationError
from pydantic_settings import SettingsConfigDict

from photobooth.appconfig import AppConfig
from photobooth.plugins.filter_ai_restyler.config import AiStyle, ComfyUIProviderConfig, FilterAiRestylerConfig
from photobooth.plugins.synchronizer.config import SynchronizerConfig
from photobooth.services.config.groups.actions import MulticameraProcessing, MultiImageJobControl, VideoProcessing
from photobooth.services.config.groups.cameras import GroupBackend, GroupCameraPicamera2, GroupCameraPyav, GroupCameras, GroupCameraV4l2
from photobooth.services.config.groups.share import ShareProcessing
from photobooth.services.config.migrations.cameras import migrate_indices
from photobooth.services.config.models.models import AnimationMergeDefinition, ImageElementConfig, TextElementConfig


def test_file_suggestions_in_editor_schema():
    files = "/api/admin/enumerate/userfiles"
    assert TextElementConfig.model_json_schema()["properties"]["font"]["list_api"] == f"{files}/fonts"
    assert ImageElementConfig.model_json_schema()["properties"]["image"]["list_api"] == f"{files}/images"
    style = AiStyle.model_json_schema()["properties"]
    assert style["preview_image"]["list_api"] == f"{files}/images"
    assert style["reference_images"]["items"]["list_api"] == f"{files}/images"
    assert ComfyUIProviderConfig.model_json_schema()["properties"]["workflow_file"]["list_api"] == files


def test_new_items_can_be_saved_without_copying_demo_actions():
    config = AppConfig()
    schema = config.get_schema()["properties"]
    data = config.get_current(True)
    counter = 0
    for group, lists in (("actions", data["actions"]), ("cameras", ["group_backends"]), ("share", ["actions"])):
        for name in lists:
            item = schema[group]["properties"][name]["items"]["default"]
            assert "id" not in item and "trigger" not in item
            counter += 1
            data[group][name].append({**item, "id": f"Added{counter:03}"})

    result = AppConfig.model_validate(data)
    result.validate_for_save()
    assert result.cameras.group_backends[-1].backend_config.backend_type == "VirtualCamera"
    assert len(result.actions.collage[-1].processing.merge_definition) == 1
    assert len(result.actions.animation[-1].processing.merge_definition) == 2
    assert result.share.actions[-1].processing.share_blocked_time == 3
    assert result.get_current()["actions"]["collage"][0]["processing"]["capture_fill_background_color"].startswith("#")


def test_editor_schema_retains_field_defaults_and_excludes_secrets():
    config = AppConfig()
    schema = config.get_schema()
    assert config.misc.secret.get_secret_value() not in json.dumps(schema)
    assert "default" not in schema["properties"]["common"]["properties"]["admin_password"]
    image = schema["properties"]["actions"]["properties"]["image"]["items"]["properties"]
    processing = image["processing"]["properties"]
    assert processing["image_filter"]["default"] == "original"
    assert processing["img_frame"]["default"]["image"] is None
    assert processing["watermark"]["default"]["enable"] is False
    assert processing["elements"]["items"]["oneOf"][0]["properties"]["font"]["default"] == TextElementConfig().model_dump(mode="json")["font"]
    sync = SynchronizerConfig()
    schema = sync.get_schema()
    assert sync.ondemandshareconfig.apikey not in json.dumps(schema)
    assert schema["properties"]["remotes"]["items"]["default"]["shareconfig"]["manual_public_link"] is None


@pytest.mark.parametrize("data", [{}, {"selected_device": "VirtualCamera", "virtualcamera": {}}])
def test_camera_requires_backend_config(data):
    with pytest.raises(ValidationError) as exc:
        GroupBackend.model_validate(data)
    assert exc.value.errors()[0]["loc"] == ("backend_config",)
    assert exc.value.errors()[0]["type"] == "missing"


def test_invalid_legacy_settings_load_but_cannot_be_saved():
    config = AppConfig()
    image = config.actions.image[0].processing
    image.elements = [TextElementConfig(text="test", font=None), ImageElementConfig()]
    image.watermark.enable = True
    config.actions.collage[0].processing.merge_definition = []
    config = AppConfig.model_validate(config.get_current(True))
    with pytest.raises(ValidationError) as exc:
        config.validate_for_save()
    assert {error["loc"] for error in exc.value.errors()} == {
        ("actions", "image", 0, "processing", "elements", 0, "font"),
        ("actions", "image", 0, "processing", "elements", 1, "image"),
        ("actions", "image", 0, "processing", "watermark", "image"),
        ("actions", "collage", 0, "processing", "merge_definition"),
    }
    config.actions.image[0].processing.elements_enable = False
    config.actions.image[0].processing.watermark.enable = False
    config.actions.collage.clear()
    with pytest.raises(ValidationError) as dangling:
        config.validate_for_save()
    assert {error["loc"] for error in dangling.value.errors()} == {("triggers", group, 1, "action_id") for group in ("buttons", "keyboard", "gpio")}
    for bindings in (config.triggers.buttons, config.triggers.keyboard, config.triggers.gpio):
        bindings.pop(1)
    config.validate_for_save()


def test_only_enabled_comfyui_requires_workflow():
    plugin = FilterAiRestylerConfig(provider=ComfyUIProviderConfig())
    plugin.common.enabled = False
    plugin.validate_for_save()
    plugin.common.enabled = True
    with pytest.raises(ValidationError) as exc:
        plugin.validate_for_save()
    assert exc.value.errors()[0]["loc"] == ("provider", "workflow_file")


def test_saved_ai_filters_survive_restart_without_style(tmp_path, monkeypatch):
    monkeypatch.setitem(AppConfig.model_config, "json_file", tmp_path / "config.json")
    data = AppConfig().get_current(True)
    style = "FilterAiRestyler.removed-style"
    for kind in ("image", "multicamera", "collage", "animation"):
        processing = data["actions"][kind][0]["processing"]
        target = processing["merge_definition"][0] if "merge_definition" in processing else processing
        target["image_filter"] = style
    config = AppConfig.model_validate(data)
    config.validate_for_save()
    config.persist()
    assert AppConfig().get_current(True)["actions"] == data["actions"]


@pytest.mark.parametrize("value", ["FilterAiRestyler.", "FilterAiRestyler.invalid.style", "FilterPilgram2.unknown"])
def test_invalid_filter_ids_still_rejected(value):
    with pytest.raises(ValidationError):
        AnimationMergeDefinition.model_validate({"image_filter": value})


def test_patch_rejects_bad_file_combinations_before_persist_or_reload(monkeypatch):
    from fastapi.exceptions import RequestValidationError

    from photobooth.container import container
    from photobooth.routers.api_admin.config import api_post_config_current

    config = AppConfig().get_current(True)
    config["actions"]["image"][0]["processing"]["img_background_file"] = None
    monkeypatch.setattr(AppConfig, "persist", lambda self: pytest.fail("invalid update persisted"))
    monkeypatch.setattr(container, "reload", lambda: pytest.fail("invalid update applied"))
    with pytest.raises(RequestValidationError) as exc:
        api_post_config_current("app", config)
    error = exc.value.errors()[0]
    assert error["loc"] == ("actions", "image", 0, "processing", "img_background_file")
    assert error["ctx"]["depends_on"] == (("actions", "image", 0, "processing", "img_background_enable"),)


def test_file_clear_and_empty_text_remain_distinct():
    data = AppConfig().get_current(True)
    field = data["actions"]["collage"][0]["processing"]["merge_definition"][0]
    field.update(description="", predefined_image=None)
    config = AppConfig.model_validate(data)
    config.validate_for_save()
    slot = config.actions.collage[0].processing.merge_definition[0]
    assert slot.description == ""
    assert slot.predefined_image is None
    field["predefined_image"] = ""
    with pytest.raises(ValidationError) as exc:
        AppConfig.model_validate(data)
    assert exc.value.errors()[0]["type"] == "path_not_file"


@pytest.mark.parametrize(
    ("model", "field"),
    [
        (GroupCameraPicamera2, "camera_num"),
        (GroupCameraPyav, "cam_framerate"),
        (MultiImageJobControl, "approve_autoconfirm_timeout"),
        (ShareProcessing, "share_blocked_time"),
    ],
)
def test_nonnegative_settings_accept_zero(model, field):
    assert getattr(model.model_validate({field: 0}), field) == 0
    assert model.model_json_schema()["properties"][field]["minimum"] == 0
    with pytest.raises(ValidationError) as exc:
        model.model_validate({field: -1})
    assert exc.value.errors()[0]["loc"] == (field,)
    assert exc.value.errors()[0]["type"] == "greater_than_equal"


def test_fractional_approval_timeout():
    assert MultiImageJobControl(approve_autoconfirm_timeout=0.5).approve_autoconfirm_timeout == 0.5


@pytest.mark.parametrize(("duration", "invalid"), [(100, 99), (500, 501)])
def test_multicamera_duration_bounds(duration, invalid):
    assert MulticameraProcessing(duration=duration).duration == duration
    with pytest.raises(ValidationError):
        MulticameraProcessing(duration=invalid)


@pytest.mark.parametrize(("model", "field"), [(VideoProcessing, "video_duration"), (AnimationMergeDefinition, "duration")])
def test_capture_and_frame_durations_require_positive_values(model, field):
    assert getattr(model.model_validate({field: 1}), field) == 1
    assert model.model_json_schema()["properties"][field]["exclusiveMinimum"] == 0
    for value in (0, -1):
        with pytest.raises(ValidationError) as exc:
            model.model_validate({field: value})
        assert exc.value.errors()[0]["loc"] == (field,)
        assert exc.value.errors()[0]["type"] == "greater_than"


@pytest.mark.parametrize("role", ["stills", "video", "multicam"])
@pytest.mark.parametrize("removed", [False, True])
def test_backend_references_survive_reordering_and_reject_disabled_or_missing(role, removed):
    config = AppConfig()
    cameras = config.cameras
    other = cameras.group_backends[0].model_copy(update={"id": "NewCam01"})
    cameras.group_backends.insert(0, other)
    field = f"backend_{role}_id"
    setattr(cameras, field, other.id)
    cameras.group_backends.reverse()
    config.validate_for_save()
    assert getattr(cameras, field) == cameras.group_backends[1].id
    if removed:
        cameras.group_backends.remove(other)
    else:
        other.enabled = False
    with pytest.raises(ValidationError) as exc:
        config.validate_for_save()
    assert [error["loc"] for error in exc.value.errors()] == [("cameras", field)]
    assert exc.value.errors()[0]["ctx"]["depends_on"] == (("cameras", "group_backends"),)


def test_legacy_camera_file_is_migrated_on_save(tmp_path):
    path = tmp_path / "config.json"

    class FileConfig(AppConfig):
        model_config = SettingsConfigDict(json_file=path)

    camera = {"backend_config": {"backend_type": "VirtualCamera"}}
    original = {"cameras": {"group_backends": [camera, camera], "index_backend_video": 1}}
    path.write_text(json.dumps(original), encoding="utf-8")
    config = FileConfig()
    assert config.cameras.backend_video_id == config.cameras.group_backends[1].id
    assert json.loads(path.read_text(encoding="utf-8")) == original
    edited = FileConfig.model_validate(config.get_current(True))
    edited.validate_for_save()
    edited.persist()
    assert "index_backend" not in path.read_text(encoding="utf-8")
    assert FileConfig().cameras == config.cameras


def test_camera_migration_is_stable_and_uses_enabled_order():
    old = {"backend_config": {"backend_type": "VirtualCamera"}}
    data = {"group_backends": [{**old, "enabled": False}, old, {**old, "id": "Existing"}], "index_backend_video": 1}
    cameras = GroupCameras.model_validate(migrate_indices(data))
    assert cameras == GroupCameras.model_validate(migrate_indices(data))
    assert "id" not in old
    assert cameras.backend_stills_id == cameras.backend_multicam_id == cameras.group_backends[1].id
    assert cameras.backend_video_id == "Existing"
    assert len({entry.id for entry in cameras.group_backends}) == 3
    assert "index_backend" not in cameras.model_dump_json()
    assert GroupCameras.model_validate_json(cameras.model_dump_json()) == cameras
    assert not list(cameras.save_issues())


@pytest.mark.parametrize("index", [-1, 1])
def test_unresolved_legacy_camera_needs_repair(index):
    cameras = GroupCameras.model_validate(migrate_indices({"index_backend_video": index}))
    assert [issue.path for issue in cameras.save_issues()] == [("backend_video_id",)]


def test_camera_ids_are_unique_and_base62(monkeypatch):
    from photobooth.services.config.config_id import new_config_id

    chars = iter("Virtual0abcDE123")
    monkeypatch.setattr("secrets.choice", lambda _: next(chars))
    assert new_config_id({"Virtual0"}) == "abcDE123"
    cameras = GroupCameras()
    cameras.group_backends.append(cameras.group_backends[0].model_copy())
    assert [issue.path for issue in cameras.save_issues()] == [("group_backends",)]
    for invalid in ("short", "123456789", "1234-678", "1234567ä"):
        with pytest.raises(ValidationError):
            GroupCameras.model_validate({"backend_stills_id": invalid})


@pytest.mark.parametrize("empty", [False, True])
def test_at_least_one_camera_must_be_enabled(empty):
    config = AppConfig()
    config.cameras.group_backends[0].enabled = False
    if empty:
        config.cameras.group_backends.clear()
    with pytest.raises(ValidationError) as exc:
        config.validate_for_save()
    assert [error["loc"] for error in exc.value.errors()] == [("cameras", "group_backends")]


@pytest.mark.parametrize("value", [0, -1])
def test_invalid_dimensions_fail_during_model_validation(value):
    data = AppConfig().get_current(True)
    for kind in ("animation", "collage"):
        data["actions"][kind][0]["processing"].update(canvas_width=value, canvas_height=value)
    data["actions"]["collage"][0]["processing"]["merge_definition"][0].update(width=value, height=value)
    with pytest.raises(ValidationError) as exc:
        AppConfig.model_validate(data)
    assert {error["loc"] for error in exc.value.errors()} == {
        *(("actions", kind, 0, "processing", dimension) for kind in ("animation", "collage") for dimension in ("canvas_width", "canvas_height")),
        *(("actions", "collage", 0, "processing", "merge_definition", 0, dimension) for dimension in ("width", "height")),
    }
    assert all(error["type"] == "greater_than" for error in exc.value.errors())


@pytest.mark.parametrize(
    ("model", "width", "height"),
    [
        (GroupCameraPicamera2, "CAPTURE_CAM_RESOLUTION_WIDTH", "CAPTURE_CAM_RESOLUTION_HEIGHT"),
        (GroupCameraPyav, "cam_resolution_width", "cam_resolution_height"),
        (GroupCameraV4l2, "CAM_RESOLUTION_WIDTH", "CAM_RESOLUTION_HEIGHT"),
        (GroupCameraV4l2, "HIRES_CAM_RESOLUTION_WIDTH", "HIRES_CAM_RESOLUTION_HEIGHT"),
    ],
)
def test_camera_dimensions_must_be_positive(model, width, height):
    with pytest.raises(ValidationError) as exc:
        model.model_validate({width: 0, height: -1})
    assert {error["loc"] for error in exc.value.errors()} == {(width,), (height,)}


def test_v4l2_frame_rate_defaults_and_slider():
    assert GroupCameraV4l2.model_validate({"backend_type": "WebcamV4l"}).framerate == 15
    field = GroupCameraV4l2.model_json_schema()["properties"]["framerate"]
    assert (field["minimum"], field["maximum"]) == (5, 25)
    assert field["ui_schema_extra"]["slider"]


def test_dimension_schema_and_new_collage_defaults():
    actions = AppConfig().get_schema()["properties"]["actions"]["properties"]
    for kind in ("animation", "collage"):
        fields = actions[kind]["items"]["properties"]["processing"]["properties"]
        assert fields["canvas_width"]["exclusiveMinimum"] == fields["canvas_height"]["exclusiveMinimum"] == 0
    slot = actions["collage"]["items"]["properties"]["processing"]["properties"]["merge_definition"]["items"]["properties"]
    assert slot["width"]["exclusiveMinimum"] == slot["height"]["exclusiveMinimum"] == 0
    new = actions["collage"]["items"]["default"]["processing"]
    assert new["merge_definition"][0]["width"] == new["canvas_width"]
    assert new["merge_definition"][0]["height"] == new["canvas_height"]


def test_nested_secret_defaults_are_not_editable_placeholders():
    from pydantic import BaseModel, Field, SecretStr

    from photobooth.services.config.baseconfig import BaseConfig, new_item_default

    class Entry(BaseModel):
        name: str = "example"
        password: SecretStr | None = SecretStr("private")

    class Plugin(BaseConfig):
        password: SecretStr = SecretStr("private")
        keys: list[SecretStr] = [SecretStr("private")]
        tokens: dict[str, SecretStr] = {"demo": SecretStr("private")}
        empty: SecretStr = SecretStr("")
        group: Entry = Entry()
        entries: list[Entry] = Field(default=[Entry()], json_schema_extra=new_item_default(Entry()))

    schema = Plugin().get_schema()
    properties = schema["properties"]
    assert "default" not in properties["password"]
    assert "default" not in properties["keys"]
    assert properties["tokens"]["default"] == {}
    assert properties["empty"]["default"] == ""
    assert properties["group"]["default"] == {"name": "example"}
    assert properties["entries"]["default"] == [{"name": "example"}]
    assert properties["entries"]["items"]["default"] == {"name": "example"}
    assert "private" not in json.dumps(schema)
    assert "********" not in json.dumps(schema)
