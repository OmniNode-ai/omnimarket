# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The owner map publisher runs as a timer unit on the host that holds the controller's state (OMN-23391).

The installer's tick passes ``--omni-home`` and ``--state-dir`` and its start check passes ``--probe``; the installer's
status reads ``last-run.json`` in the state directory as the unit's heartbeat.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_floor_owner_map_publish_effect.runtime_floor_owner_map_publish import (
    main,
)

pytestmark = pytest.mark.unit

JOURNAL = ".onex_state/floor-simple/emissions.jsonl"


def _setup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    state: bool,
    overlay: bool = True,
) -> list[str]:
    controller = tmp_path / "controller"
    controller.mkdir()
    if state:
        (controller / "state.json").write_text(
            json.dumps({"leases": [{"pr": "o/r#1", "lease_id": 7}], "causes": []}),
            encoding="utf-8",
        )
    record = tmp_path / "overlay.yaml"
    if overlay:
        record.write_text("bus: inmemory\nprojection_id: owner_map\n", encoding="utf-8")
    monkeypatch.setenv("LANDING_STATE_DIR", str(controller))
    monkeypatch.setenv("ONEX_FLOOR_OWNER_MAP_OVERLAY", str(record))
    return [
        "--omni-home",
        str(tmp_path / "home"),
        "--state-dir",
        str(tmp_path / "evidence"),
    ]


def test_a_tick_publishes_and_leaves_its_heartbeat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    argv = _setup(tmp_path, monkeypatch, state=True)
    assert main(argv) == 0
    beat = json.loads((tmp_path / "evidence" / "last-run.json").read_text("utf-8"))
    assert beat["published"] is True
    assert beat["entries"] == 1
    assert (tmp_path / "home" / JOURNAL).is_file()


def test_a_tick_without_the_controller_state_says_so_in_its_heartbeat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    argv = _setup(tmp_path, monkeypatch, state=False)
    assert main(argv) == 1
    beat = json.loads((tmp_path / "evidence" / "last-run.json").read_text("utf-8"))
    assert beat["published"] is False


def test_the_probe_runs_no_pass_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    argv = _setup(tmp_path, monkeypatch, state=True)
    assert main([*argv, "--probe"]) == 0
    assert not (tmp_path / "evidence").exists()
    assert not (tmp_path / "home").exists()


def test_the_probe_refuses_a_host_without_the_overlay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    argv = _setup(tmp_path, monkeypatch, state=True, overlay=False)
    assert main([*argv, "--probe"]) == 65
