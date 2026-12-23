import json
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from pydantic import ValidationError
from pydantic_settings import SettingsConfigDict
from sqlalchemy import event

from photobooth.appconfig import AppConfig
from photobooth.database import database
from photobooth.services.config.action_ids import UnknownActionError
from photobooth.services.config.groups.triggers import GroupTriggers
from photobooth.services.config.migrations import migrate_config
from photobooth.services.config.models.trigger import GpioTrigger, KeyboardTrigger, UiTrigger


def test_migrate_trigger_file(tmp_path):
    path = tmp_path / "config.json"

    class FileConfig(AppConfig):
        model_config = SettingsConfigDict(json_file=path)

    legacy = FileConfig().get_current(True)
    triggers = legacy.pop("triggers")
    for group in [*legacy["actions"].values(), legacy["share"]["actions"]]:
        for row in group:
            target = row.pop("id")
            row["trigger"] = {}
            for name, old in (("buttons", "ui_trigger"), ("keyboard", "keyboard_trigger"), ("gpio", "gpio_trigger")):
                binding = next((b.copy() for b in triggers[name] if b["action_id"] == target), {})
                binding.pop("action_id", None)
                binding.pop("enabled", None)
                row["trigger"][old] = binding
    legacy["actions"]["image"][0]["trigger"]["ui_trigger"].update(show_button=False, custom_color="#ff0000", use_custom_color=True)
    path.write_text(json.dumps(legacy), encoding="utf-8")
    cfg = FileConfig()
    cfg.validate_for_save()
    assert json.loads(path.read_text(encoding="utf-8")) == legacy
    assert FileConfig().triggers == cfg.triggers
    assert [b.title for b in cfg.triggers.buttons] == [b["title"] for b in triggers["buttons"]]
    image = cfg.actions.image[0]
    assert not cfg.triggers.buttons[0].enabled
    assert cfg.triggers.buttons[0].use_custom_color
    assert cfg.triggers.buttons[0].action_id == image.id == cfg.triggers.keyboard[0].action_id == cfg.triggers.gpio[0].action_id
    assert cfg.triggers.keyboard[-1].action_id == cfg.share.actions[0].id
    assert len(cfg.triggers.keyboard) == 6
    assert len(cfg.triggers.gpio) == 11
    partial = FileConfig.model_validate({"actions": {"image": cfg.get_current(True)["actions"]["image"]}})
    assert partial.triggers == cfg.triggers
    switched = FileConfig.model_validate({"triggers": {"gpio_enabled": True}})
    assert switched.triggers.gpio_enabled and switched.triggers.buttons == cfg.triggers.buttons
    assert switched.triggers.gpio == cfg.triggers.gpio
    edited = FileConfig.model_validate(cfg.get_current(True))
    edited.validate_for_save()
    edited.persist()
    assert FileConfig().triggers == cfg.triggers
    assert "trigger" not in json.loads(path.read_text(encoding="utf-8"))["share"]["actions"][0]


def test_partial_migration_and_explicit_empty_bindings():
    cfg = AppConfig.model_validate(migrate_config({"actions": {"image": []}}))
    cfg.validate_for_save()
    assert len(cfg.triggers.buttons) == 7
    empty = AppConfig.model_validate(migrate_config({"triggers": {}}))
    assert empty.triggers == GroupTriggers()
    empty.validate_for_save()


def test_action_identity_and_references():
    cfg = AppConfig()
    action = cfg.actions.image[0]
    copy = action.model_copy(update={"id": "NewImage"})
    cfg.actions.image.insert(0, copy)
    action.name = "Renamed"
    cfg.triggers.keyboard.append(KeyboardTrigger(action_id=action.id, keycode=" "))
    cfg.validate_for_save()
    assert cfg.resolve_action(cfg.triggers.buttons[0].action_id) == ("image", action)
    copy.id = cfg.share.actions[0].id
    with pytest.raises(ValidationError, match="unique"):
        cfg.validate_for_save()
    with pytest.raises(UnknownActionError):
        cfg.resolve_action(copy.id)


def test_trigger_conflicts_and_disabled_bindings():
    cfg = AppConfig()
    target = cfg.actions.video[0].id
    cfg.triggers.keyboard.append(KeyboardTrigger(action_id=target, keycode="i"))
    cfg.triggers.gpio.append(GpioTrigger(action_id=target, pin="27"))
    cfg.triggers.buttons.append(UiTrigger(action_id=target))
    with pytest.raises(ValidationError) as exc:
        cfg.validate_for_save()
    assert {e["loc"][-1] for e in exc.value.errors()} == {"keycode", "pin", "title"}
    assert all(item.pin != "27" or item.action_id == "job.next" for item in cfg.triggers.active_gpio(set()))
    cfg.triggers.keyboard[-1].enabled = False
    cfg.triggers.gpio[-1].trigger_on = "longpress"
    cfg.triggers.buttons[-1].icon = "movie"
    cfg.validate_for_save()


def test_counter_database_migration(tmp_path):
    root = Path(database.__file__).parent / "alembic"
    cfg = Config(root / "alembic.ini")
    cfg.set_main_option("script_location", str(root))
    url = f"sqlite:///{tmp_path / 'old.sqlite'}"
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "543b0c11a790")
    engine = sa.create_engine(url)
    with engine.begin() as conn:
        conn.exec_driver_sql("INSERT INTO usagestats VALUES ('image', 14, '2026-01-01 10:00:00')")
        conn.exec_driver_sql("INSERT INTO sharelimits VALUES ('Print', 7, '2026-01-01 10:00:00'), ('Removed', 8, '2026-01-02 10:00:00')")

    def interrupt(conn, cursor, statement, parameters, context, executemany):
        if "CREATE TABLE usagestats" in statement:
            raise RuntimeError("interrupted")

    event.listen(sa.engine.Engine, "before_cursor_execute", interrupt)
    try:
        with pytest.raises(RuntimeError, match="interrupted"):
            command.upgrade(cfg, "head")
    finally:
        event.remove(sa.engine.Engine, "before_cursor_execute", interrupt)
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT count FROM sharelimits WHERE action='Print'").scalar() == 7
    command.upgrade(cfg, "head")
    with engine.begin() as conn:
        assert conn.exec_driver_sql("SELECT action_id FROM usagestats").all() == []
        conn.exec_driver_sql("INSERT INTO usagestats (action_id,action_type,count) VALUES ('First001', 'share', 3)")
        assert conn.exec_driver_sql("SELECT action_id FROM sharelimits").all() == []
        conn.exec_driver_sql("INSERT INTO sharelimits (action_id,count) VALUES ('First001', 2)")
    command.upgrade(cfg, "head")
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT action_id,action_type,count FROM usagestats").all() == [("First001", "share", 3)]
        assert conn.exec_driver_sql("SELECT action_id,count FROM sharelimits").all() == [("First001", 2)]
    command.downgrade(cfg, "543b0c11a790")
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT action FROM sharelimits").all() == []
        assert conn.exec_driver_sql("SELECT action FROM usagestats").all() == []
    engine.dispose()


def test_conflicting_legacy_shortcuts_are_repairable():
    row = AppConfig().actions.image[0].model_dump(mode="json", exclude={"id"})
    row["trigger"] = {"keyboard_trigger": {"keycode": "p"}, "gpio_trigger": {"pin": "23"}}
    cfg = AppConfig.model_validate(migrate_config({"actions": {"image": [row]}}))
    with pytest.raises(ValidationError) as exc:
        cfg.validate_for_save()
    assert {e["loc"][-1] for e in exc.value.errors()} == {"keycode", "pin"}
    assert not any(binding.pin == "23" for binding in cfg.triggers.active_gpio(set()))
    cfg.triggers.keyboard[0].keycode = "i"
    cfg.triggers.gpio[0].pin = "27"
    cfg.validate_for_save()


def test_legacy_hardware_pins_and_system_protection():
    hardware = {"gpio_pin_shutdown": 0, "gpio_pin_reboot": 8, "gpio_pin_job_next": 9, "gpio_pin_job_reject": 10, "gpio_pin_job_abort": 11}
    cfg = AppConfig.model_validate(migrate_config({"hardwareinputoutput": hardware}))
    cfg.validate_for_save()
    controls = {b.action_id: b for b in cfg.triggers.gpio if "." in b.action_id}
    assert {key: b.pin for key, b in controls.items()} == {
        "system.shutdown": "0",
        "system.reboot": "8",
        "job.next": "9",
        "job.reject": "10",
        "job.abort": "11",
    }
    assert "hardwareinputoutput" not in cfg.get_current(True)
    assert not AppConfig.model_validate(migrate_config({"hardwareinputoutput": hardware, "triggers": {"gpio": []}})).triggers.gpio
    shutdown = controls["system.shutdown"]
    shutdown.trigger_on = "pressed"
    with pytest.raises(ValidationError, match="long press"):
        cfg.validate_for_save()
    assert shutdown not in cfg.triggers.active_gpio(set())
    shutdown.trigger_on = "longpress"
    shutdown.pin = " 27 "
    with pytest.raises(ValidationError, match="dedicated"):
        cfg.validate_for_save()
    assert all(b.pin.strip() != "27" for b in cfg.triggers.active_gpio(set()))
    shutdown.enabled = False
    controls["job.next"].pin = "23"
    with pytest.raises(ValidationError, match="already assigned"):
        cfg.validate_for_save()


def test_migration_ids_follow_names_and_handle_duplicates():
    row = AppConfig().actions.image[0].model_dump(mode="json", exclude={"id"})
    rows = [dict(row, name=name, trigger={"gpio_trigger": {"pin": 0}}) for name in ("A", "B", "A")]
    cfg = AppConfig.model_validate(migrate_config({"actions": {"image": rows}}))
    other = AppConfig.model_validate(migrate_config({"actions": {"image": rows[1:] + rows[:1]}}))
    assert len({r.id for r in cfg.actions.image}) == 3
    assert cfg.actions.image[1].id == other.actions.image[0].id
    assert cfg.triggers.gpio[0].pin == "0"
    assert all("id" not in r and "trigger" in r for r in rows)


def test_trigger_switch_migration_and_order():
    hardware = {"keyboard_input_enabled": True, "gpio_enabled": True}
    cfg = AppConfig.model_validate(migrate_config({"hardwareinputoutput": hardware}))
    assert cfg.triggers.keyboard_input_enabled and cfg.triggers.gpio_enabled
    assert cfg.triggers.keyboard and cfg.triggers.gpio
    schema = cfg.get_schema()["properties"]
    assert "hardwareinputoutput" not in schema
    assert list(schema["triggers"]["properties"]) == ["buttons", "keyboard_input_enabled", "keyboard", "gpio_enabled", "gpio"]
    mixed = AppConfig.model_validate(migrate_config({"hardwareinputoutput": hardware, "triggers": {"gpio_enabled": False, "keyboard": []}}))
    assert mixed.triggers.keyboard_input_enabled and not mixed.triggers.gpio_enabled
    assert not mixed.triggers.keyboard


@pytest.mark.parametrize("alias", ["GPIO17", "17", "BOARD11", "BCM17", "J8:11"])
def test_legacy_pin_aliases_and_placeholder_names(alias):
    row = AppConfig().actions.image[0].model_dump(mode="json", exclude={"id"})
    row.update(name="default action", trigger={"ui_trigger": {"title": "Portrait"}, "gpio_trigger": {"pin": alias}})
    cfg = AppConfig.model_validate(migrate_config({"actions": {"image": [row]}}))
    assert cfg.actions.image[0].name == "Portrait"
    assert cfg.triggers.gpio[0].pin == "17"
    with pytest.raises(ValidationError, match="dedicated"):
        cfg.validate_for_save()


def test_gpio_number_and_short_press_validation():
    cfg = AppConfig()
    target = cfg.actions.video[0].id
    for invalid in ("GPIO17", "017", "28", "invalid"):
        cfg.triggers.gpio[0].pin = invalid
        with pytest.raises(ValidationError, match="BCM"):
            cfg.validate_for_save()
    cfg.triggers.gpio[0].pin = "16"
    cfg.triggers.gpio.append(GpioTrigger(action_id=target, pin="16", trigger_on="released"))
    cfg.validate_for_save()
    cfg.triggers.gpio.append(GpioTrigger(action_id=target, pin="16", trigger_on="longpress"))
    with pytest.raises(ValidationError, match="either pressed or released"):
        cfg.validate_for_save()
    cfg.triggers.gpio[-2].action_id = "job.next"
    cfg.validate_for_save()


def test_legacy_empty_or_null_hardware_pins_are_disabled():
    hardware = {"gpio_pin_shutdown": "", "gpio_pin_reboot": None, "gpio_pin_job_abort": "  "}
    cfg = AppConfig.model_validate(migrate_config({"hardwareinputoutput": hardware}))
    cfg.validate_for_save()
    controls = {b.action_id: b for b in cfg.triggers.gpio if b.action_id in ("system.shutdown", "system.reboot", "job.abort")}
    assert all(b.pin == "" and not b.enabled for b in controls.values())
