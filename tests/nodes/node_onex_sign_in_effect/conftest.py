# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The sign-in tests of OMN-25070 test the browser path, so they run with the browser sign-in required.

OMN-26044: the node contract's ``require_browser_login`` defaults to false, and with no terminal on stdin
``onex login`` never opens a browser. Those older tests drive the browser, the code sign-in and the sign-in
gate on a person's terminal, so this fixture gives them that world: the contract with the setting true and
a terminal for stdin. A test module that tests the key path overrides ``browser_sign_in_world`` with a fixture
of the same name that does nothing.
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
import yaml

SETTINGS = "omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_settings"
CLI = "omnimarket.nodes.node_onex_sign_in_effect.cli"


@pytest.fixture(autouse=True)
def browser_sign_in_world(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = importlib.import_module(SETTINGS)
    document = yaml.safe_load(settings.CONTRACT_PATH.read_text(encoding="utf-8"))
    document["config"]["sign_in"]["require_browser_login"] = True
    path: Path = tmp_path_factory.mktemp("contract") / "contract.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    monkeypatch.setattr(settings, "CONTRACT_PATH", path)
    monkeypatch.setattr(
        importlib.import_module(CLI), "_stdin_is_terminal", lambda: True
    )
