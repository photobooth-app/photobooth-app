import re
from collections.abc import Iterator
from typing import LiteralString

from pydantic import BaseModel, ConfigDict, Field

from .. import action_ids as ids
from ..baseconfig import SaveIssue, new_item_default
from ..enabled_if import enabled_if
from ..models.trigger import BCM_PATTERN, GpioTrigger, KeyboardTrigger, UiTrigger


class GroupTriggers(BaseModel):
    model_config = ConfigDict(title="Triggers", json_schema_extra=enabled_if(keyboard_input_enabled=("keyboard",), gpio_enabled=("gpio",)))

    buttons: list[UiTrigger] = Field(
        default=[],
        title="UI buttons",
        description="Capture buttons appear on the home screen and share buttons in the gallery, in list order.",
        json_schema_extra=new_item_default(UiTrigger(action_id=ids.IMAGE), exclude={"action_id"}),
    )
    keyboard_input_enabled: bool = Field(
        default=False, title="Enable keyboard shortcuts", description="Listen for key releases in connected browsers."
    )
    keyboard: list[KeyboardTrigger] = Field(
        default=[],
        title="Keyboard shortcuts",
        description="Share shortcuts use the latest media item and default parameters without a dialog.",
        json_schema_extra=new_item_default(KeyboardTrigger(action_id=ids.IMAGE), exclude={"action_id"}),
    )
    gpio_enabled: bool = Field(default=False, title="Enable GPIO bindings", description="Enable Raspberry Pi GPIO input through GPIO Zero.")
    gpio: list[GpioTrigger] = Field(
        default=[],
        title="GPIO bindings",
        description="Share uses the latest item with defaults. Job controls may share capture inputs. System controls require a dedicated pin and a two-second longpress.",
        json_schema_extra=new_item_default(GpioTrigger(action_id=ids.IMAGE), exclude={"action_id"}),
    )

    def gpio_errors(self, share_ids: set[str]) -> dict[int, LiteralString]:
        errors: dict[int, LiteralString] = {}
        pins: dict[str, list[int]] = {}
        holds = {b.pin.strip() for b in self.gpio if b.enabled and b.trigger_on == "longpress"}
        for i, binding in enumerate(self.gpio):
            if not binding.enabled:
                continue
            pin = binding.pin.strip()
            if not re.fullmatch(BCM_PATTERN, pin):
                errors[i] = "Choose a BCM pin number from 0 to 27."
                continue
            if binding.action_id in ids.SYSTEM and binding.trigger_on != "longpress":
                errors[i] = "System controls require longpress."
            previous = pins.setdefault(pin, [])
            for j in previous:
                other = self.gpio[j]
                pair = {binding.action_id, other.action_id}
                if pair.intersection(ids.SYSTEM):
                    errors[i] = errors[j] = "System controls require a dedicated GPIO pin."
                elif binding.trigger_on == other.trigger_on or (pin in holds and "longpress" not in (binding.trigger_on, other.trigger_on)):
                    # Only capture and job control run in mutually exclusive states.
                    if (binding.action_id in ids.JOB) != (other.action_id in ids.JOB) and not pair.intersection(share_ids):
                        continue
                    errors[i] = errors[j] = (
                        "This GPIO input is already assigned."
                        if binding.trigger_on == other.trigger_on
                        else "With longpress, choose either pressed or released for the short press."
                    )
            previous.append(i)
        return errors

    def active_gpio(self, share_ids: set[str]) -> Iterator[GpioTrigger]:
        errors = self.gpio_errors(share_ids)
        for i, binding in enumerate(self.gpio):
            if binding.enabled and i not in errors:
                yield binding

    def save_issues(self, targets: dict[str, str]) -> Iterator[SaveIssue]:
        errors = self.gpio_errors({key for key, kind in targets.items() if kind == "share"})
        for group in ("buttons", "keyboard", "gpio"):
            seen = set()
            for index, binding in enumerate(getattr(self, group)):
                path = (group, index)
                if binding.action_id not in targets and not (
                    isinstance(binding, GpioTrigger) and (binding.action_id in ids.SYSTEM or binding.action_id in ids.JOB)
                ):
                    yield SaveIssue((*path, "action_id"), "Choose an existing action.")
                if not binding.enabled:
                    continue
                if isinstance(binding, UiTrigger):
                    if not (binding.title.strip() or binding.icon.strip()):
                        yield SaveIssue((*path, "title"), "Provide a button label or icon.", ((*path, "icon"), (*path, "enabled")))
                    continue
                if isinstance(binding, GpioTrigger):
                    if index in errors:
                        yield SaveIssue((*path, "pin"), errors[index], ((group,),))
                    continue
                if not binding.keycode:
                    yield SaveIssue((*path, "keycode"), "Choose a key.", ((*path, "enabled"),))
                elif binding.keycode in seen:
                    yield SaveIssue((*path, "keycode"), "This input is already assigned to an enabled trigger.", ((group,),))
                seen.add(binding.keycode)


def default_triggers() -> GroupTriggers:
    triggers = GroupTriggers()
    for target, title, icon, key, pin in (
        (ids.IMAGE, "Image", "photo_camera", "i", "27"),
        (ids.COLLAGE, "Collage", "auto_awesome_mosaic", "c", "22"),
        (ids.ANIMATION, "Animation", "animated_images", "g", "24"),
        (ids.VIDEO, "Boomerang", "movie", "v", "25"),
        (ids.MULTICAMERA, "Wigglegram", "3d", "w", "12"),
        (ids.PRINT, "Direct Print", "print", "p", "23"),
        (ids.COPIES, "Print Copies", "print", "", ""),
        (ids.MAIL, "Send Mail", "mail", "", ""),
    ):
        triggers.buttons.append(UiTrigger(action_id=target, title=title, icon=icon))
        if key:
            triggers.keyboard.append(KeyboardTrigger(action_id=target, keycode=key))
        if pin:
            triggers.gpio.append(GpioTrigger(action_id=target, pin=pin))
    for target, pin in (("system.shutdown", "17"), ("system.reboot", "18"), ("job.next", "27"), ("job.reject", "22"), ("job.abort", "20")):
        triggers.gpio.append(GpioTrigger(action_id=target, pin=pin, trigger_on="longpress" if target in ids.SYSTEM else "pressed"))
    return triggers
