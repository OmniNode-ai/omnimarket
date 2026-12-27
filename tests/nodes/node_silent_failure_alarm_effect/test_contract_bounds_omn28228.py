# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The alarm's bounds are read from its node contract, and a configuration key overrides one (OMN-28228)."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest
import yaml

from omnimarket.models import model_contract_section_layering as layering
from omnimarket.nodes.node_silent_failure_alarm_effect.handlers.quiet_host_repair import (
    QuietHostRepairPlanner,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.models.model_drainer_watch_options import (
    ModelDrainerWatchOptions,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.models.model_quiet_host_repair import (
    ModelHostDrainerCommand,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.models.model_silent_failure_alarm_options import (
    ModelSilentFailureAlarmOptions,
)

pytestmark = pytest.mark.unit

CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_silent_failure_alarm_effect/contract.yaml"
)

# The values the code held before they moved (OMN-28228 keeps each the same).
BEFORE = {
    "option_defaults": {
        "min_merges_per_hour": 5,
        "min_lanes_placed_per_hour": 1,
        "lane_send_cap_minutes": 15,
        "controller_merge_window": 60,
        "hook_events_timeout_seconds": 120,
        "capture_repair_cooldown_minutes": 120,
        "capture_max_repairs": 8,
        "dispatch_max_per_run": 3,
        "job_exit_threshold": 1,
        "job_cooldown_minutes": 120,
        "job_max_opened": 6,
        "job_reraise_after_minutes": 240,
        "install_failure_threshold": 3,
        "install_failure_window_minutes": 360,
        "install_failure_reraise_minutes": 240,
    },
    "drainer_option_defaults": {
        "probe_timeout_seconds": 30,
        "repair_timeout_seconds": 600,
        "settle_seconds": 10,
        "stale_minutes": 15,
    },
    "drainer_command_defaults": {"timeout_seconds": 660},
}


def _build(section: str, extra: dict[str, object], root: Path) -> object:
    if section == "option_defaults":
        return ModelSilentFailureAlarmOptions.model_validate(
            {"registry_root": root, **extra}
        )
    if section == "drainer_option_defaults":
        base = dict.fromkeys(("state_dir", "installer", "home", "registry_root"), root)
        return ModelDrainerWatchOptions.model_validate({**base, **extra})
    return ModelHostDrainerCommand.model_validate({"command": ("run",), **extra})


@pytest.mark.parametrize("section", sorted(BEFORE))
def test_the_contract_declares_the_values_the_code_held(section: str) -> None:
    declared = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))[section]
    assert declared == BEFORE[section]


@pytest.mark.parametrize("section", sorted(BEFORE))
def test_each_bound_is_read_from_the_contract(
    section: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A changed contract value reaches the model, so the model holds no default of its own."""
    changed = {key: value + 1000 for key, value in BEFORE[section].items()}
    monkeypatch.setattr(layering, "load_packaged_contract_section", lambda *_: changed)
    built = _build(section, {}, tmp_path)
    assert {key: getattr(built, key) for key in changed} == changed


@pytest.mark.parametrize("section", sorted(BEFORE))
def test_a_configuration_key_overrides_one_bound(section: str, tmp_path: Path) -> None:
    first, *rest = BEFORE[section]
    built = _build(section, {first: BEFORE[section][first] + 7}, tmp_path)
    assert getattr(built, first) == BEFORE[section][first] + 7
    assert {key: getattr(built, key) for key in rest} == {
        key: BEFORE[section][key] for key in rest
    }


def test_the_repair_planner_reads_its_bounds_from_the_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    changed = {"capture_repair_cooldown_minutes": 7, "capture_max_repairs": 2}
    monkeypatch.setattr(layering, "load_packaged_contract_section", lambda *_: changed)
    planner = QuietHostRepairPlanner(watches={}, read_events=lambda: ({}, ""))
    assert cast("int", planner._max_repairs) == 2
    assert planner._cooldown.total_seconds() == 7 * 60
    passed = QuietHostRepairPlanner(
        watches={}, read_events=lambda: ({}, ""), max_repairs=5
    )
    assert passed._max_repairs == 5
