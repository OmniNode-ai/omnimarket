# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The alarm reads the read-only hosts from the host-drift fleet overlay, the setting the fold honours (OMN-27878)."""

from __future__ import annotations

from pathlib import Path

from omnimarket.nodes.node_silent_failure_alarm_effect.handlers.fold_absence_reader import (
    load_read_only_hosts,
)


def test_read_only_hosts_come_from_the_fleet_overlay(tmp_path: Path) -> None:
    overlay = tmp_path / "host_drift_fleet" / "overlay.yaml"
    overlay.parent.mkdir()
    overlay.write_text(
        "hosts: [host-a, host-b]\nread_only_hosts: [host-b]\nheartbeat_stale_seconds: 900\n",
        encoding="utf-8",
    )
    env = {"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path)}
    assert load_read_only_hosts(env) == ("host-b",)


def test_an_absent_overlay_leaves_every_host_required(tmp_path: Path) -> None:
    env = {"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "none")}
    assert load_read_only_hosts(env) == ()
