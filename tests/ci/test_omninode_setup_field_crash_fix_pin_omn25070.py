"""The customer package pins an omnimarket release that carries the setup field crash fix.

Kept in its own file so the merge-base control of repo-evidence / dod-verify,
which runs the merge base's copy of a bound test file, finds no such file there
and fails, instead of deselecting a test the merge base does not have.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.version import Version

PYPROJECT = (
    Path(__file__).resolve().parents[2]
    / "packages"
    / "omninode-onex"
    / "pyproject.toml"
)

# omnimarket 0.4.327 is the first release in which typing in the setup key or
# URL field no longer crashes the TUI (OMN-26613, omnimarket#6735); a customer
# install pinned below it gets the crash.
SETUP_FIELD_CRASH_FIX_RELEASE = Version("0.4.327")


@pytest.mark.unit
def test_omnimarket_pin_carries_the_setup_field_crash_fix() -> None:
    with PYPROJECT.open("rb") as stream:
        dependencies = tomllib.load(stream)["project"]["dependencies"]
    pins = {
        Requirement(str(item)).name: Requirement(str(item)) for item in dependencies
    }
    pinned = Version(next(iter(pins["omnimarket"].specifier)).version)
    assert pinned >= SETUP_FIELD_CRASH_FIX_RELEASE, pinned
