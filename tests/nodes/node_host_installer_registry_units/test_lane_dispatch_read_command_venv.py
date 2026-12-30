# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane dispatch unit reads the ledger through a venv every lab host holds, and fails once when it does not (OMN-26412).

Measured on a lab host: the onex-lane-dispatch timer fired every minute and all 1405 runs in 24 hours exited 1, because the unit's
read command named an interpreter under the registry's omnibase_infra venv, which that host does not provision. The units that
read the ledger on a lab host name the dispatch venv; this unit now does too, an install refuses naming the variable while
the first word of the read command is not an executable file on the host, and the tick itself exits 3 naming it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from omnimarket.nodes.node_lane_dispatch_intake_effect import runtime_lane_dispatch_tick
from tests.nodes.node_host_installer_registry_units.test_overlay_root_declared_by_host_table import (
    OVERLAYS_REPO,
    handler,
    overlays_clone,
    row,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units import request

pytestmark = pytest.mark.unit

CLONE = OVERLAYS_REPO.split("/")[1]
UNIT = "lane-dispatch-systemd"
READ = "ONEX_LEDGER_BUS_READ_COMMAND"
DISPATCH_VENV = "{registry_root}/.onex-dispatch-venv/bin/python "
INFRA_VENV = "omnibase_infra/.venv"


def test_the_unit_reads_the_ledger_through_the_dispatch_venv_and_declares_it_executable() -> (
    None
):
    unit = load_units()[UNIT]
    assert unit["environment"][READ].startswith(DISPATCH_VENV)
    assert INFRA_VENV not in unit["environment"][READ]
    assert unit["executable_environment"] == [READ]


def test_no_lab_host_unit_reading_through_the_dispatch_append_names_the_infra_venv() -> (
    None
):
    for name in ("lane-dispatch-systemd", "ledger-host-mirror-systemd"):
        unit = load_units().get(name)
        if unit is not None:
            assert INFRA_VENV not in unit["environment"][READ], name


def _environment(tmp_path: Path, mode: str) -> dict[str, str]:
    clone = tmp_path / "clone" / CLONE
    clone.mkdir(parents=True)
    host_handler = handler(
        (
            row(
                "host-under-test",
                **{clone.name: overlays_clone(str(tmp_path / "clone"))},
            ),
        )
    )
    return host_handler.environment(
        request(tmp_path, unit=UNIT, mode=mode, host_name="host-under-test"),
        load_units()[UNIT],
    )


def test_an_install_is_refused_while_the_read_command_interpreter_is_absent(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match=READ):
        _environment(tmp_path, "install")


def test_an_install_passes_once_the_dispatch_venv_holds_an_executable(
    tmp_path: Path,
) -> None:
    python = tmp_path / "omni" / ".onex-dispatch-venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("#!/bin/sh\n", encoding="utf-8")
    python.chmod(0o755)
    assert _environment(tmp_path, "install")[READ].startswith(str(python))


def test_the_tick_exits_3_naming_the_absent_interpreter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    absent = tmp_path / "omnibase_infra" / ".venv" / "bin" / "onex"
    monkeypatch.setenv(
        runtime_lane_dispatch_tick.READ_COMMAND_ENV, f"{absent} ledger query --stdin"
    )
    monkeypatch.setenv(
        runtime_lane_dispatch_tick.APPEND_COMMAND_ENV, f"{tmp_path}/python append"
    )
    monkeypatch.setenv(runtime_lane_dispatch_tick.PLUGIN_ROOT_ENV, str(tmp_path))
    state = tmp_path / "state"
    code = runtime_lane_dispatch_tick.main(
        ["--omni-home", str(tmp_path), "--state-dir", str(state)]
    )
    assert code == 3
    assert str(absent) in capsys.readouterr().err
    assert (
        str(absent)
        in json.loads((state / "last-run.json").read_text(encoding="utf-8"))[
            "indeterminate"
        ]
    )


def test_the_tick_allows_a_loaded_host_read_longer_than_the_measured_70_seconds() -> (
    None
):
    assert runtime_lane_dispatch_tick.READ_TIMEOUT_SECONDS >= 90
