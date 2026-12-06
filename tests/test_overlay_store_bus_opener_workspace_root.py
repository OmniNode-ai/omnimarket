# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay store's bus opener takes the workspace root the caller already holds.

The landing controller carries ONEX_WORKSPACE_CONFIG_ROOT and no OMNIBASE_PATH; the goal ticket rule read then refused with
"cannot locate the lane declaration: no workspace root is set".
"""

from __future__ import annotations

from pathlib import Path

import pytest
from omnibase_infra.cli.delegate_lane import (
    DelegateLaneSelectionError,
    resolve_lane_declaration_path,
)

from omnimarket.handlers.overlay_store.bus_opener import workspace_root


def _config_root(tmp_path: Path) -> Path:
    declaration = tmp_path / "config" / "lab" / "ci_bus_lanes.yaml"
    declaration.parent.mkdir(parents=True)
    declaration.write_text("lanes: {}\n", encoding="utf-8")
    return tmp_path


def test_config_root_alone_locates_the_lane_declaration(tmp_path: Path) -> None:
    root = _config_root(tmp_path)
    environ = {"ONEX_WORKSPACE_CONFIG_ROOT": str(root)}
    resolved = workspace_root(environ)
    assert resolved is not None, "no workspace root is set"
    # Resolve under the same environment the controller carries.
    import os
    from unittest import mock

    with mock.patch.dict(os.environ, environ, clear=False):
        assert (
            resolve_lane_declaration_path(resolved)
            == (root / "config" / "lab" / "ci_bus_lanes.yaml").resolve()
        )


def test_omnibase_path_still_wins(tmp_path: Path) -> None:
    assert workspace_root(
        {"OMNIBASE_PATH": "/ws", "ONEX_WORKSPACE_CONFIG_ROOT": str(tmp_path)}
    ) == Path("/ws")


def test_no_root_at_all_stays_unset_and_refuses() -> None:
    """Positive control: with nothing declared the opener returns None and the resolver refuses by name."""
    assert workspace_root({}) is None
    with pytest.raises(DelegateLaneSelectionError, match="no workspace root is set"):
        resolve_lane_declaration_path(None)
