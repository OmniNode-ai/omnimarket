# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""These tests run the node on the overlay each one writes, never on the settings store of the host that runs them.

A host's shell may declare its settings store, and a declared store is read before the overlay file: on such a host the node
under test answered with the host's live window and repositories (OMN-19998).
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_host_settings_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Drop the declared store and move the two roots its bootstrap file is searched under, as ``tests/conftest.py`` does."""
    monkeypatch.delenv("ONEX_WORKSPACE_CONFIG_ROOT", raising=False)
    empty = tmp_path_factory.mktemp("no-host-settings")
    for variable in ("HOME", "OMNI_HOME"):
        monkeypatch.setenv(variable, str(empty))
