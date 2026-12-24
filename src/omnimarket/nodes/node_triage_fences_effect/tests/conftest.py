# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""These tests run the node on the overlay each one writes, never on the settings store of the host that runs them.

A host's shell may declare its settings store, and a declared store is read before the overlay file: on such a host the node
under test answered with the host's live window and repositories (OMN-19998).
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_host_settings_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ONEX_WORKSPACE_CONFIG_ROOT", raising=False)
