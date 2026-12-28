# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The probe installs omninode-onex at a concrete ==X.Y.Z pin (OMN-26043 AC7).

A new client release must not change what the probe grades, so the argv the clean machine runs names an exact version,
whether the guide's own line is bare or already pinned.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from omnimarket.nodes.node_delegation_check_probe_effect.handlers.grade_customer_guide import (
    ONEX_CLIENT_PIN,
    parse_install_line,
)

_PIN = re.compile(r"^omninode-onex==\d+\.\d+\.\d+$")


def test_a_bare_guide_line_is_installed_at_the_concrete_pin() -> None:
    line = parse_install_line("uv tool install --python 3.12 omninode-onex")
    assert line.argv is not None
    assert line.argv[-1] == f"omninode-onex=={ONEX_CLIENT_PIN}"
    assert _PIN.match(line.argv[-1])
    assert line.package == "omninode-onex"


def test_a_range_in_the_guide_line_is_replaced_by_the_pin() -> None:
    line = parse_install_line("uv tool install --python 3.12 omninode-onex~=0.0.1")
    assert line.argv is not None
    assert line.argv[-1] == f"omninode-onex=={ONEX_CLIENT_PIN}"


def test_a_guide_line_already_pinned_keeps_its_own_version() -> None:
    line = parse_install_line("uv tool install --python 3.12 omninode-onex==0.0.3")
    assert line.argv is not None
    assert line.argv[-1] == "omninode-onex==0.0.3"


def test_the_pin_is_concrete() -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+", ONEX_CLIENT_PIN)


def test_the_pin_is_at_most_one_release_behind_the_client() -> None:
    """OMN-28064: a pin left four releases behind graded a client no new customer installs, and read red on it."""
    project = (
        Path(__file__).parents[3] / "packages" / "omninode-onex" / "pyproject.toml"
    )
    current = tomllib.loads(project.read_text(encoding="utf-8"))["project"]["version"]
    major, minor, patch = (int(part) for part in current.split("."))
    pin = tuple(int(part) for part in ONEX_CLIENT_PIN.split("."))
    assert pin >= (major, minor, max(patch - 1, 0))
