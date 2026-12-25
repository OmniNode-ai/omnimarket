# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The customer onex package installs the omnimarket that serves OmniDash v1.1.18.

OMN-25104 AC16. omnimarket v0.4.333 is the first release cut after
omnimarket#7270 moved the dashboard bundle pin to OmniDash v1.1.18. A customer
install of omninode-onex that pins an older omnimarket serves v1.1.17, whose
Overview cards overlap, and a release that keeps the old package version never
reaches the people who already installed it.
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.version import Version

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE = REPO_ROOT / "packages" / "omninode-onex"
FIRST_RELEASE_WITH_DASHBOARD_1118 = Version("0.4.333")
LAST_RELEASE_WITH_DASHBOARD_1117 = Version("0.0.1.post1")


def _project() -> dict[str, object]:
    data = tomllib.loads((PACKAGE / "pyproject.toml").read_text(encoding="utf-8"))
    project = data["project"]
    assert isinstance(project, dict)
    return project


@pytest.mark.unit
def test_onex_pins_an_omnimarket_release_that_serves_dashboard_1118() -> None:
    dependencies = _project()["dependencies"]
    assert isinstance(dependencies, list)
    pins = {Requirement(str(d)).name: Requirement(str(d)) for d in dependencies}
    (spec,) = list(pins["omnimarket"].specifier)
    assert spec.operator == "==", spec
    assert Version(spec.version) >= FIRST_RELEASE_WITH_DASHBOARD_1118, spec


@pytest.mark.unit
def test_onex_ships_under_a_new_version_and_its_installer_matches() -> None:
    version = str(_project()["version"])
    assert Version(version) > LAST_RELEASE_WITH_DASHBOARD_1117, version
    installer = json.loads((PACKAGE / "installer.json").read_text(encoding="utf-8"))
    # Amended 2026-12-08 (OMN-25070 amendment 6): the installer pins no version;
    # it installs the package index's latest, so any release matches it.
    assert "version" not in installer, installer
