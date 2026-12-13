# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``schedule install --profile live`` fills a seam key the overlay does not carry from the contract's declared defaults.

An install from an overlay root that holds none of the six seam keys rendered a unit whose pool, brake, stop and ticket
seams all answered ``unconfigured:<key>``, so the tick exited 3 and placed no lane. The contract owns the defaults; an
overlay that sets a key still wins.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.models.model_floor_fill_live_settings import (
    SEAM_KEYS,
)
from omnimarket.nodes.node_floor_fill_orchestrator.tests.support import OVERLAY
from omnimarket.nodes.node_floor_fill_orchestrator.tests.test_floor_fill_live_binding import (
    live_section,
)
from omnimarket.nodes.node_floor_fill_orchestrator.tests.test_floor_fill_schedule_live import (
    _install_live,
    _registry,
    exec_words,
)

pytestmark = pytest.mark.unit


def _rendered_live(
    tmp_path: Path, section: dict[str, object], root: Path
) -> dict[str, object]:
    code, out, err = _install_live(
        tmp_path, section, "--dry-run", "--profile", "live", omni_root=root
    )
    assert code == 0, err
    document = json.loads(exec_words(out)[4])
    assert document["floor_fill"] == OVERLAY
    return dict(document["floor_fill_live"])


def _without_seams(tmp_path: Path) -> dict[str, object]:
    return {k: v for k, v in live_section(tmp_path).items() if k not in SEAM_KEYS}


def test_absent_seam_keys_are_filled_from_the_contract_defaults(tmp_path: Path) -> None:
    root = _registry(tmp_path)
    live = _rendered_live(tmp_path, _without_seams(tmp_path), root)
    assert live["pool_snapshot_path"] == str(
        root / ".onex_state/lane-host-pool-snapshot/pool.json"
    )
    assert live["andon_state_dir"] == str(root / ".onex_state/exception-queue")
    assert live["pool_record_suffix"] == ".read-at.json"
    assert live["pool_snapshot_max_age_seconds"] == 180
    assert live["pool_engine"] == "claude_sonnet"
    assert live["mint_timeout_seconds"] == 30.0


def test_control_a_seam_key_the_overlay_sets_wins_over_the_default(
    tmp_path: Path,
) -> None:
    root = _registry(tmp_path)
    section = _without_seams(tmp_path)
    section["pool_engine"] = "set-by-overlay"
    section["pool_snapshot_max_age_seconds"] = 60
    live = _rendered_live(tmp_path, section, root)
    assert live["pool_engine"] == "set-by-overlay"
    assert live["pool_snapshot_max_age_seconds"] == 60
    assert live["pool_record_suffix"] == ".read-at.json"
