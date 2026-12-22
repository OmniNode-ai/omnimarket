# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane-pr-open unit appends over the dispatch venv every lab host carries (OMN-28049).

The unit's ``ONEX_LEDGER_BUS_APPEND_COMMAND`` named ``.onex_state/installed-units/dev-deploy-reading/omnimarket/.venv/bin/python``,
a tree that exists only on the host that installed that reading. On the host running this unit every append ended ENOENT ("answer ... not appended: ledger append did not run"),
3,064 answers piled up as a backlog and each 300 s tick retried them until its 280 s limit ended the run: 0 successes of 962 starts
from 2026-12-14 to 2026-12-21. The command now runs from ``{registry_root}/.onex-dispatch-venv``, which every lab host
carries and which holds ``omnimarket.work_ledger_bus.cli``.
"""

from __future__ import annotations

import copy
import shutil
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from tests.nodes.node_host_installer_registry_units.test_overlay_root_declared_by_host_table import (
    BREW_PYTHON,
    LINUX_PYTHON,
    OVERLAYS_REPO,
    handler,
    overlays_clone,
    row,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units import (
    make_checkout,
    request,
)

UNIT = "lane-pr-open"
ENTRY = "src/omnimarket/nodes/node_lane_pr_open_effect/runtime_lane_pr_open_tick.py"
CLONE = OVERLAYS_REPO.split("/")[1]
APPEND_ENV = "ONEX_LEDGER_BUS_APPEND_COMMAND"
DISPATCH_PYTHON = "{registry_root}/.onex-dispatch-venv/bin/python"
MODULE = "omnimarket.work_ledger_bus.cli append"

pytestmark = pytest.mark.unit


def _runs_from_dispatch_venv(spec: dict[str, object]) -> bool:
    environment = spec.get("environment") or {}
    assert isinstance(environment, dict)
    command = str(environment.get(APPEND_ENV, ""))
    return (
        command.startswith(f"{DISPATCH_PYTHON} -m {MODULE} ")
        and "installed-units" not in command
    )


def test_the_unit_appends_from_the_dispatch_venv() -> None:
    assert _runs_from_dispatch_venv(load_units()[UNIT])


def test_failing_control_the_old_installed_units_path_is_detected() -> None:
    spec = copy.deepcopy(load_units()[UNIT])
    spec["environment"][APPEND_ENV] = (
        "{registry_root}/.onex_state/installed-units/dev-deploy-reading/omnimarket/.venv/bin/python "
        f"-m {MODULE} --bus-lane dev --omnibase-path {{registry_root}}"
    )
    assert not _runs_from_dispatch_venv(spec)


def test_the_rendered_unit_names_the_dispatch_venv_under_the_registry_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units.interpreter_present",
        lambda path: path in (BREW_PYTHON, LINUX_PYTHON),
    )
    monkeypatch.setattr(
        shutil, "which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )
    make_checkout(tmp_path / "omni" / "omnimarket", entry=ENTRY)
    result = handler(
        (row("host-a", **{CLONE: overlays_clone(f"/data/omninode/{CLONE}")}),)
    ).handle(
        request(
            tmp_path,
            unit=UNIT,
            mode="dry-run",
            host_name="host-a",
            ledger_host_name="host-a",
        )
    )
    assert result.status == "success", result.stderr
    assert (
        ".onex-dispatch-venv/bin/python -m omnimarket.work_ledger_bus.cli append"
        in result.rendered
    )
    assert "installed-units/dev-deploy-reading" not in result.rendered
