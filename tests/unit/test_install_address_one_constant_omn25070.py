# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One constant holds the install address (OMN-25070 0.0.4, item A2).

Failure modes each test catches: a second copy of the installer's address in
src, so a move of the address misses one of them; update and uninstall naming
different addresses; the constant drifting from the one the installer pins in
packages/omninode-onex/installer.json.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from omnimarket.models import install_address
from omnimarket.nodes.node_onex_uninstall_effect.handlers import handler_onex_uninstall
from omnimarket.nodes.node_onex_update_effect.handlers import handler_onex_update

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
#: The one place the address is written: the service endpoint catalog, which the
#: URL authority gate requires for every URL in src.
HOME = SRC / "omnimarket" / "configs" / "service_endpoints.yaml"
#: Any address that ends in install.sh, in any file type in src.
ADDRESS = re.compile(r"https?://[^\s\"'`)>]*install\.sh")


def test_the_constant_is_the_address_the_installer_pins() -> None:
    pinned = json.loads((ROOT / "packages/omninode-onex/installer.json").read_text())
    assert pinned["install_url"] == install_address.INSTALL_URL
    assert f"curl -fsSL {pinned['install_url']} | bash" == install_address.INSTALL_LINE


def test_update_and_uninstall_use_the_constant() -> None:
    assert handler_onex_update.INSTALL_LINE is install_address.INSTALL_LINE
    assert handler_onex_uninstall.INSTALL_LINE is install_address.INSTALL_LINE


def test_no_second_copy_of_the_address_is_in_src() -> None:
    copies = [
        f"{path.relative_to(ROOT)}:{number}: {match.group(0)}"
        for path in sorted(SRC.rglob("*"))
        if path.is_file() and path != HOME and path.suffix != ".pyc"
        for number, line in enumerate(
            path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1
        )
        for match in ADDRESS.finditer(line)
    ]
    assert copies == [], "the install address lives in one place: " + "; ".join(copies)
