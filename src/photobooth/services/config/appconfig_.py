"""
AppConfig class providing central config
file called appconfig_ to avoid conflicts with the singleton appconfig in __init__
"""

import logging
from collections.abc import Iterator
from datetime import datetime

from pydantic import Field, PrivateAttr
from pydantic_settings import SettingsConfigDict

from ... import CONFIG_PATH
from . import messages
from .action_ids import CAPTURE_TYPES, UnknownActionError
from .baseconfig import BaseConfig, SaveIssue
from .config_id import ConfigId
from .groups.actions import GroupActions
from .groups.cameras import GroupCameras
from .groups.common import GroupCommon
from .groups.mediaprocessing import GroupMediaprocessing
from .groups.misc import GroupMisc
from .groups.share import GroupShare
from .groups.triggers import GroupTriggers, default_triggers
from .groups.uisettings import GroupUiSettings
from .migrations import AppJsonSource
from .ui_labels import ui_labels

logger = logging.getLogger(__name__)


class AppConfig(BaseConfig):
    """
    AppConfig class glueing all together

    In the case where a value is specified for the same Settings field in multiple ways, the selected value is determined as follows
    (in descending order of priority):

    1 Arguments passed to the Settings class initialiser.
    2 Environment variables, e.g. my_prefix_special_function as described above.
    3 Variables loaded from a dotenv (.env) file.
    4 Variables loaded from the secrets directory.
    5 The default field values for the Settings model.
    """

    model_config = SettingsConfigDict(
        json_file=f"{CONFIG_PATH}config.json",
        json_schema_extra=ui_labels(
            "App",
            common="Common",
            actions="Actions",
            share="Share",
            triggers="Triggers",
            mediaprocessing="Media Processing",
            uisettings="User Interface",
            cameras="Cameras",
            misc="Miscellaneous",
        ),
    )

    _processed_at: datetime = PrivateAttr(default_factory=datetime.now)  # private attributes

    # groups -> setting items
    common: GroupCommon = Field(default_factory=GroupCommon)
    actions: GroupActions = Field(default_factory=GroupActions)
    share: GroupShare = Field(default_factory=GroupShare)
    triggers: GroupTriggers = Field(default_factory=default_triggers)
    mediaprocessing: GroupMediaprocessing = Field(default_factory=GroupMediaprocessing)
    uisettings: GroupUiSettings = Field(default_factory=GroupUiSettings)
    cameras: GroupCameras = Field(default_factory=GroupCameras)
    misc: GroupMisc = Field(default_factory=GroupMisc)

    json_source = AppJsonSource

    def action_lists(self):
        for kind in CAPTURE_TYPES:
            yield kind, getattr(self.actions, kind)
        yield "share", self.share.actions

    def action_registry(self):
        registry = {}
        for kind, actions in self.action_lists():
            for action in actions:
                registry[action.id] = (kind, action) if action.id not in registry else None
        return registry

    def resolve_action(self, action_id: ConfigId):
        match = self.action_registry().get(action_id)
        if match is None:
            raise UnknownActionError(action_id)
        return match

    def save_issues(self) -> Iterator[SaveIssue]:
        registry = self.action_registry()
        for kind, actions in self.action_lists():
            if any(registry[action.id] is None for action in actions):
                path = ("share", "actions") if kind == "share" else ("actions", kind)
                yield SaveIssue(path, messages.ACTION_IDS_UNIQUE)
        targets = {key: entry[0] for key, entry in registry.items() if entry}
        for issue in self.triggers.save_issues(targets):
            yield issue.prefixed("triggers")
        overlay = self.uisettings.livestream_frameoverlay
        if overlay.enable and not overlay.image:
            yield SaveIssue(
                ("uisettings", "livestream_frameoverlay", "image"),
                messages.FRAME_OVERLAY_IMAGE_MISSING,
                (("uisettings", "livestream_frameoverlay", "enable"),),
            )

        for issue in self.cameras.save_issues():
            yield issue.prefixed("cameras")
        for kind, actions in (("image", self.actions.image), ("collage", self.actions.collage), ("animation", self.actions.animation)):
            for i, action in enumerate(actions):
                for issue in action.processing.save_issues():
                    yield issue.prefixed("actions", kind, i, "processing")
