"""Run the tests and benchmarks in an empty directory.

The app keeps all its data relative to the working directory, and importing photobooth already creates the folders
there. So the directory is changed here, before any test module imports the app.
"""

import os
import shutil
import tempfile
from pathlib import Path

import pytest

_invocation_path = Path.cwd()
# resolved, because Windows may hand out a short 8.3 name and macOS a symlink, and tests compare paths with relative_to
_working_path = Path(tempfile.mkdtemp(prefix="photobooth-tests-")).resolve()
os.chdir(_working_path)


def pytest_configure(config: pytest.Config):
    # saved benchmark results are meant to be kept, so they stay where pytest was started
    if config.getoption("benchmark_storage", None) == "file://./.benchmarks":
        config.option.benchmark_storage = str(_invocation_path / ".benchmarks")


def pytest_unconfigure(config: pytest.Config):
    os.chdir(_invocation_path)  # Windows cannot remove the working directory
    shutil.rmtree(_working_path, ignore_errors=True)
