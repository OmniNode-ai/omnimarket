# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23258: the work-ledger-parity-receipt unit installs as a systemd timer on a Linux host.

The hourly parity receipt writer runs on a systemd host. Its declaration was launchd only, so an install there
ran ``launchctl``. The declaration now carries a ``systemd`` block beside its launchd fields; the Mac still installs
the launchd job from the same declaration.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units import (
    Recorder,
    make_checkout,
    request,
)

pytestmark = pytest.mark.unit

HANDLER = "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units"
UNIT = "work-ledger-parity-receipt"
ENTRY = "src/omnimarket/nodes/node_work_ledger_parity_receipt_effect/runtime_parity_receipt.py"
MODULE = (
    "omnimarket.nodes.node_work_ledger_parity_receipt_effect.runtime_parity_receipt"
)
LINUX_LABEL = "onex-work-ledger-parity-receipt"


def test_linux_host_installs_the_parity_receipt_as_a_systemd_timer_and_calls_no_launchctl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    branch = tmp_path / "branch"
    revision = make_checkout(branch, entry=ENTRY)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(f"{HANDLER}.interpreter_present", lambda _path: True)
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )
    run = Recorder()
    result = HandlerRegistryUnits(run).handle(
        request(
            tmp_path,
            unit=UNIT,
            mode="install",
            project_path=str(branch),
            expected_revision=revision,
        )
    )
    assert result.status == "success", result.stderr
    assert [c for c in run.calls if c and c[0] == "launchctl"] == []
    unit_dir = tmp_path / "home/.config/systemd/user"
    service = (unit_dir / f"{LINUX_LABEL}.service").read_text(encoding="utf-8")
    timer = (unit_dir / f"{LINUX_LABEL}.timer").read_text(encoding="utf-8")
    assert f'"-m" "{MODULE}"' in service
    assert "TimeoutStartSec=1020" in service
    assert "ONEX_LEDGER_PARITY_PG_PORT=" in service
    assert "OnUnitActiveSec=3600" in timer
    assert f"Unit={LINUX_LABEL}.service" in timer
