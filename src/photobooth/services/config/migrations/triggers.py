"""Read pre-v10 action and hardware settings without mutating the source file."""

from typing import Any

from gpiozero.pins.pi import PiBoardInfo

from .. import action_ids as ids
from ..config_id import new_config_id
from ..groups.triggers import default_triggers

FACTORY_TARGETS = {
    "actions.image": (ids.IMAGE,),
    "actions.collage": (ids.COLLAGE,),
    "actions.animation": (ids.ANIMATION,),
    "actions.video": (ids.VIDEO,),
    "actions.multicamera": (ids.MULTICAMERA,),
    "share.actions": (ids.PRINT, ids.COPIES, ids.MAIL),
}
HARDWARE_KEYS = {
    "system.shutdown": "gpio_pin_shutdown",
    "system.reboot": "gpio_pin_reboot",
    "job.next": "gpio_pin_job_next",
    "job.reject": "gpio_pin_job_reject",
    "job.abort": "gpio_pin_job_abort",
}
# GPIO Zero's standard 40-pin J8 header aliases, without opening a hardware device.
_HEADER = PiBoardInfo.from_revision(0xA02082).headers["J8"]
_ALIASES = {alias: pin.name[4:] for pin in _HEADER.pins.values() if pin.name.startswith("GPIO") for alias in pin.names}


def migrate_pin(pin):
    if pin is None:
        return ""
    value = str(pin).strip().upper()
    return _ALIASES.get(value, value)


def migrate_action(row, source, used, bindings):
    if not isinstance(row, dict):
        return row
    row = row.copy()
    if "id" not in row:
        row["id"] = new_config_id(used, migration_seed=f"{source}-{row.get('name', '')}")
        used.add(row["id"])
    legacy = row.pop("trigger", {})
    if not isinstance(legacy, dict):
        raise ValueError(f"Invalid trigger in {source}")
    button = legacy.get("ui_trigger", {})
    keyboard = legacy.get("keyboard_trigger", {})
    gpio = legacy.get("gpio_trigger", {})
    if not all(isinstance(item, dict) for item in (button, keyboard, gpio)):
        raise ValueError(f"Invalid trigger in {source}")
    if source.startswith("actions.") and row.get("name", "default action") == "default action":
        row["name"] = str(button.get("title") or "").strip() or ids.ACTION_SOURCES[source]
    if button:
        button = button.copy()
        visible = button.pop("show_button", True) if button.get("title") or button.get("icon") else False
        bindings["buttons"].append({**button, "enabled": visible, "action_id": row["id"]})
    if keyboard.get("keycode"):
        bindings["keyboard"].append({**keyboard, "action_id": row["id"]})
    if gpio.get("pin") not in (None, ""):
        bindings["gpio"].append({**gpio, "pin": migrate_pin(gpio["pin"]), "action_id": row["id"]})
    return row


def migrate_triggers(data: Any) -> Any:
    if not isinstance(data, dict):
        return data

    result = data.copy()
    hardware = result.pop("hardwareinputoutput", {})
    if not isinstance(hardware, dict):
        raise ValueError("Invalid hardwareinputoutput configuration")
    switches = {key: hardware[key] for key in ("keyboard_input_enabled", "gpio_enabled") if key in hardware}
    if "triggers" in result:
        if isinstance(result["triggers"], dict):
            triggers = {**switches, **result["triggers"]}
            if isinstance(triggers.get("gpio"), list):
                triggers["gpio"] = [
                    {**item, "pin": migrate_pin(item["pin"])} if isinstance(item, dict) and "pin" in item else item for item in triggers["gpio"]
                ]
            result["triggers"] = triggers
        return result

    if not data.keys() & {"actions", "share", "hardwareinputoutput"}:
        return result
    defaults = default_triggers().model_dump(mode="json", include={"buttons", "keyboard", "gpio"})
    lists = {}
    used = {button["action_id"] for button in defaults["buttons"]}
    for source in FACTORY_TARGETS:
        section, name = source.split(".")
        group = data.get(section)
        if isinstance(group, dict) and isinstance(group.get(name), list):
            lists[source] = group[name]
            used.update(row["id"] for row in group[name] if isinstance(row, dict) and isinstance(row.get("id"), str))

    bindings = {"buttons": [], "keyboard": [], "gpio": []}
    for source in FACTORY_TARGETS:
        section, name = source.split(".")
        if source in lists:
            rows = [migrate_action(row, source, used, bindings) for row in lists[source]]
            result[section] = {**result[section], name: rows}
        else:
            # Only omitted lists inherit their factory bindings.
            targets = FACTORY_TARGETS[source]
            for group, items in defaults.items():
                bindings[group].extend(item for item in items if item["action_id"] in targets)

    for item in defaults["gpio"]:
        target = item["action_id"]
        if target in HARDWARE_KEYS:
            key = HARDWARE_KEYS[target]
            if key in hardware:
                migrated_pin = migrate_pin(hardware[key])
                item["pin"] = migrated_pin
                if not migrated_pin:
                    item["enabled"] = False
            bindings["gpio"].append(item)
    return {**result, "triggers": {**switches, **bindings}}
