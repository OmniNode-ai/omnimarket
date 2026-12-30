# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: the host retention uv cache systemd unit."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units import (
    Recorder,
    make_checkout,
    request,
)

pytestmark = pytest.mark.unit

LINUX_PYTHON = "/usr/bin/python3.12"
HANDLER = "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units"
UNIT = "host-retention-uv-cache-systemd"
MODULE = "omnimarket.nodes.node_host_retention_effect.runtime_host_retention_tick"
ENTRY = "src/omnimarket/nodes/node_host_retention_effect/runtime_host_retention_tick.py"
CREDENTIAL_NAME = re.compile(
    r"TOKEN|SECRET|PASSWORD|CREDENTIAL|API_KEY|PRIVATE_KEY", re.I
)


@pytest.fixture(autouse=True)
def linux_python(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{HANDLER}.interpreter_present", lambda path: path == LINUX_PYTHON
    )
    monkeypatch.setattr(
        shutil, "which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


def test_registry_units_contract_declares_the_module_overlay_root_and_host_input() -> (
    None
):
    unit = load_units()[UNIT]
    assert unit["platform"] == "systemd"
    assert unit["module"] == MODULE
    assert unit["entry_file"] == ENTRY
    assert unit["probe_argv"] == ["--probe"]
    assert unit["environment"]["ONEX_SKILL_OVERLAY_ROOTS"] == "{overlays_root}"
    assert unit["environment_inputs"] == {
        "ONEX_HOST_NAME": "ledger_host_name",
        "ONEX_RETENTION_ARCHIVE_ROOT": "retention_archive_root",
    }
    assert unit["required_environment_inputs"] == ["ONEX_HOST_NAME"]
    assert unit["environment_path_overrides"] == ["ONEX_SKILL_OVERLAY_ROOTS"]
    assert unit["environment_refuse_worktree_paths"] == ["ONEX_SKILL_OVERLAY_ROOTS"]
    assert unit["schedule"]["start_interval"] == 21600
    assert unit["schedule"]["run_timeout_s"] == 3600
    assert unit["schedule"]["run_at_load"] is False
    assert (
        unit["evidence_file"]
        == ".local/state/omni/host-retention-uv-cache/last-run.json"
    )
    assert unit["state_directory"] == ".onex_state/host-retention-uv-cache"
    assert not CREDENTIAL_NAME.search("\n".join(unit["environment"]))


def test_registry_units_contract_renders_the_pinned_service_and_timer(
    tmp_path: Path,
) -> None:
    unit = load_units()[UNIT]
    branch = tmp_path / "branch"
    revision = make_checkout(branch, entry=unit["entry_file"])
    recorder = Recorder()
    handler = HandlerRegistryUnits(recorder)
    pinned = request(
        tmp_path,
        unit=UNIT,
        mode="dry-run",
        project_path=str(branch),
        expected_revision=revision,
    )
    result = handler.handle(pinned)
    assert result.status == "success", result.stderr
    assert result.revision == revision
    assert "OnUnitActiveSec=21600" in result.rendered.splitlines()
    assert "Unit=onex-host-retention-uv-cache.service" in result.rendered.splitlines()
    exec_line = next(
        line for line in result.rendered.splitlines() if line.startswith("ExecStart=")
    )
    omni = str(tmp_path / "omni")
    evidence = str((tmp_path / "home" / unit["evidence_file"]).parent)
    assert (
        f'"python" "-m" "{MODULE}" "--omni-home" "{omni}" "--state-dir" "{evidence}"'
        in exec_line
    )
    assert handler.tick_arguments(
        request(tmp_path, unit=UNIT, mode="dry-run"), unit
    ) == ["--omni-home", omni, "--state-dir", evidence]

    refused = handler.handle(pinned.model_copy(update={"expected_revision": "0" * 40}))
    assert refused.status == "failure"
    assert "not the expected revision" in refused.stderr
    assert not refused.rendered


def test_the_uv_cache_timer_starts_at_a_fixed_random_offset_of_its_host(
    tmp_path: Path,
) -> None:
    """OMN-28167, AC149: every lab host keeps the same calendar slots, so without an offset they walk in the same minute.

    ``FixedRandomDelay`` makes systemd derive the offset from the machine id, the user and the unit name, so each host has
    its own and keeps it across reloads.
    """
    unit = load_units()[UNIT]
    branch = tmp_path / "branch"
    revision = make_checkout(branch, entry=unit["entry_file"])
    result = HandlerRegistryUnits(Recorder()).handle(
        request(
            tmp_path,
            unit=UNIT,
            mode="dry-run",
            project_path=str(branch),
            expected_revision=revision,
        )
    )

    assert result.status == "success", result.stderr
    lines = result.rendered.splitlines()
    calendar = lines.index("OnCalendar=*-*-* 00/6:00:00")
    assert lines[calendar + 1 : calendar + 4] == [
        "Persistent=true",
        "RandomizedDelaySec=3600",
        "FixedRandomDelay=true",
    ]


def test_a_timer_with_no_declared_offset_is_rendered_as_before() -> None:
    assert HandlerRegistryUnits.random_delay_lines("u", {"start_interval": 60}) == ""


@pytest.mark.parametrize("value", [0, -1, 21600, 90000, "3600", True, 1.5])
def test_an_offset_that_is_not_a_delay_inside_the_interval_is_refused(
    value: object,
) -> None:
    with pytest.raises(ValueError, match="random_delay_seconds"):
        HandlerRegistryUnits.random_delay_lines(
            "u", {"start_interval": 21600, "random_delay_seconds": value}
        )
