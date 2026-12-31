# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: no launchd unit syncs a canonical clone's venv on a tick (OMN-26785).

`uv run` without `--no-sync` re-syncs the project's venv to its own lock on every tick, which swapped omnibase-core
under the dispatch venv every 300 s on the operator Mac. Every launchd unit that runs `uv run` against the registry
clone must render `--no-sync`; at the merge base the silent-failure-alarm, rescue-patch-review and
consumer-group-guard units render without it and the parametrized test fails for each.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units import (
    BREW_PYTHON,
    Recorder,
    make_checkout,
    plist_of,
    request,
)

pytestmark = pytest.mark.unit

LAUNCHD_UNITS = sorted(
    name
    for name, unit in load_units().items()
    if unit.get("platform") == "launchd" and unit.get("kind") == "registry_module_tick"
)


@pytest.fixture(autouse=True)
def brew_python(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units.interpreter_present",
        lambda path: path == BREW_PYTHON,
    )
    # These tests render the Mac's launchd jobs; the host's platform selects them, so a Linux runner pins it.
    monkeypatch.setattr(
        "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units.host_platform",
        lambda: "darwin",
    )


def test_the_three_units_named_by_the_swap_are_among_the_launchd_units() -> None:
    """Positive control: the parametrization below covers the units that swapped the venv."""
    assert {
        "consumer-group-guard",
        "silent-failure-alarm",
        "rescue-patch-review",
    } <= set(LAUNCHD_UNITS)


@pytest.mark.parametrize("unit", LAUNCHD_UNITS)
def test_a_launchd_unit_running_uv_run_renders_no_sync(
    unit: str, tmp_path: Path
) -> None:
    make_checkout(
        tmp_path / "omni" / "omnimarket",
        entry=load_units()[unit]["entry_file"],
    )
    result = HandlerRegistryUnits(Recorder()).handle(
        request(
            tmp_path,
            unit=unit,
            mode="install",
            appender_root=str(tmp_path / "appender"),
            host_table_path=str(tmp_path / "hosts.yaml"),
            hook_events_database_file=str(tmp_path / "declared/overlay.yaml"),
            path_overrides={
                name: "h200"
                if name == "LAB_WORK_HOST_NAME"
                else str(tmp_path / "skill-roots")
                for name in load_units()[unit].get("environment_path_overrides") or []
            },
        )
    )
    assert result.status == "success", result.stderr
    args = plist_of(result.rendered)["ProgramArguments"]
    assert "run" in args
    assert args[args.index("run") - 1].endswith("uv"), args
    assert "--no-sync" in args, args
    assert args.index("--no-sync") < args.index("--project"), args
