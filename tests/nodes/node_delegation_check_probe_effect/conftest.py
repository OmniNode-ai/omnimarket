"""Hermetic settings store for the probe tick's tests (OMN-26921).

The tick reads the settings store before any overlay file. A lab host serves a store snapshot, so a test that writes overlay
files and passes no ``store_reader`` read the host's store instead and failed there while passing on a hosted runner. The
default reader serves nothing here; a test that wants a store row passes its own ``store_reader``.
"""

from __future__ import annotations

import pytest

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.nodes.node_delegation_check_probe_effect import (
    runtime_delegation_check_probe_tick as tick,
)


@pytest.fixture(autouse=True)
def _no_ambient_settings_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    def serves_nothing(overlay_id: str) -> object:
        raise NodeOverlayError(f"overlay {overlay_id}: no store in this test")

    monkeypatch.setattr(tick, "read_overlay", serves_nothing)
    monkeypatch.delenv("ONEX_SKILL_OVERLAY_ROOTS", raising=False)
    # The resolver also names roots under the registry root and the home directory; point both at an empty directory.
    empty = tmp_path_factory.mktemp("no-ambient-overlays")
    monkeypatch.delenv("OMNIBASE_PATH", raising=False)
    monkeypatch.setenv("OMNI_HOME", str(empty))
    monkeypatch.setenv("HOME", str(empty))
