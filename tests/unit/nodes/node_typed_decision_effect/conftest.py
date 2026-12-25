# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed-decision tests decide with the engine the contract pins (OMN-24293)."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_host_engine_overlay(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """A host overlay saying ``engine: local`` must not change these tests.

    The overlay roots the resolver reads are removed and HOME points at an empty
    folder; a test of the overlay passes its own document explicitly.
    """
    for name in ("ONEX_SKILL_OVERLAY_ROOTS", "OMNIBASE_PATH", "OMNI_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("overlay-free-home")))
