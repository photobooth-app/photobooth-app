"""Version deadlines for removing temporary compatibility code."""

import tomllib
from pathlib import Path

from packaging.version import Version

with (Path(__file__).resolve().parents[3] / "pyproject.toml").open("rb") as project:
    CURRENT_VERSION = Version(tomllib.load(project)["project"]["version"])


def test_legacy_camera_migration_expiry():
    assert CURRENT_VERSION < Version("11.0.0.dev0"), "Remove migrations.cameras.migrate_indices, its legacy migration tests and this deadline test."


def test_legacy_trigger_migration_expiry():
    assert CURRENT_VERSION < Version("11.0.0.dev0"), "Remove migrate_triggers, its legacy tests and this deadline test."


def test_digicamcontrol_migration_expiry():
    assert CURRENT_VERSION < Version("12.0.0.dev0"), "Remove migrations.cameras.migrate_digicamcontrol, its tests and this deadline test."
