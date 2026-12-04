# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Gateway tests never read the host's own overlay documents (OMN-24293)."""

from __future__ import annotations

from pathlib import Path

import pytest

HOST_OVERLAY_ENV = ("ONEX_SKILL_OVERLAY_ROOTS", "OMNIBASE_PATH", "OMNI_HOME")


@pytest.fixture(autouse=True)
def _no_host_overlay_roots(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Start each gateway test without the host's overlay roots.

    The overlay root resolver reads ONEX_SKILL_OVERLAY_ROOTS, then the folders beside
    OMNIBASE_PATH and OMNI_HOME, then the store under HOME. On a host that holds a real
    gateway settings document, the "no settings document" refusal read it and answered
    401 instead of 503. The three variables are removed and HOME points at an empty
    folder that is not the test's own tmp_path.
    """
    for name in HOST_OVERLAY_ENV:
        monkeypatch.delenv(name, raising=False)
    home: Path = tmp_path_factory.mktemp("overlay-free-home")
    monkeypatch.setenv("HOME", str(home))
