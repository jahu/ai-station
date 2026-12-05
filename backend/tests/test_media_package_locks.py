"""Offline regression coverage for PyAV in station package locks."""

import re
from pathlib import Path

import pytest
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "lock_path",
    [
        "requirements.lock",
        "requirements-dev.lock",
        "packaging/linux/requirements.lock",
        "packaging/macos/checks.lock",
    ],
)
def test_primary_media_locks_skip_the_yanked_pyav_release(lock_path):
    pins = re.findall(r"^av==([^\s;\\]+)", (ROOT / lock_path).read_text(), re.MULTILINE)
    assert len(pins) == 1, f"{lock_path} needs exactly one PyAV pin"
    assert Version(pins[0]) >= Version("19.0.2"), f"{lock_path} pins PyAV {pins[0]} below the fixed release"
