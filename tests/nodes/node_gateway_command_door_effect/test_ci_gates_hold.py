# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The door's own tests and metadata meet two gates that refused the pull request: suppression growth and declared imports."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
TEST_DIR = REPO_ROOT / "tests/nodes/node_gateway_command_door_effect"
NODE_DIR = REPO_ROOT / "src/omnimarket/nodes/node_gateway_command_door_effect"
SUPPRESSION = re.compile(r"#\s*(type" + r":\s*ignore|no" + r"qa|pragma:\s*no cover)")


def test_the_door_tests_carry_no_suppression_comment() -> None:
    carrying = sorted(
        path.name
        for path in TEST_DIR.glob("*.py")
        if path != Path(__file__) and SUPPRESSION.search(path.read_text("utf-8"))
    )
    assert carrying == []


def test_the_suppression_pattern_finds_one_when_present() -> None:
    marker = "# " + "type" + ": ignore[arg-type]"
    assert SUPPRESSION.search(f"x = f()  {marker}")
    assert not SUPPRESSION.search("x = cast(Protocol, f())")


def test_metadata_declares_the_settings_store_protocol_package_the_node_imports() -> (
    None
):
    imports_spi = any(
        "omnibase_spi" in path.read_text("utf-8") for path in NODE_DIR.glob("*.py")
    )
    assert imports_spi
    metadata = yaml.safe_load((NODE_DIR / "metadata.yaml").read_text("utf-8"))
    names = {re.split(r"[<>=\[ ]", dep)[0] for dep in metadata["dependencies"]}
    assert "omnibase-spi" in names
