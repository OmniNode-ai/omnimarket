# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A unit that declares what it holds on a GPU is refused when the card cannot hold it (OMN-28167).

The card figures are the ones read on a lab host: a chat model server declared in no units document held 18.6 GiB of a
24 GiB card, so speech servers started beside it ran out of memory on every start.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_host_installer_net_units.handlers.handler_net_units import (
    HandlerNetUnits,
)
from omnimarket.nodes.node_host_installer_net_units.models.model_net_units import (
    ModelNetUnitsRequest,
)

pytestmark = pytest.mark.unit

CARD = "GPU-test-card"
PAYLOAD = "[Service]\nExecStart=/bin/serve\n"


def _unit(name: str, resident_gib: float | None) -> dict[str, object]:
    declared: dict[str, object] = {
        "kind": "systemd-system-service",
        "platform": "linux",
        "hosts": ["pool-a"],
        "service": f"{name}.service",
        "files": [
            {
                "content": PAYLOAD,
                "destination": f"/etc/systemd/system/{name}.service",
                "mode": "0644",
            }
        ],
    }
    if resident_gib is not None:
        declared["card_memory"] = {"card": "1", "resident_gib": resident_gib}
    return declared


class _Host:
    def __init__(self, processes: str, smi_exit: int = 0) -> None:
        self.processes = processes
        self.smi_exit = smi_exit
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if argv[0] != "nvidia-smi":
            return subprocess.CompletedProcess(argv, 3, "inactive\n", "")
        out = f"1, {CARD}, 24564\n" if "query-gpu" in argv[1] else self.processes
        return subprocess.CompletedProcess(argv, self.smi_exit, out, "")


def _plan(
    tmp_path: Path,
    units: dict[str, dict[str, object]],
    holders: dict[str, tuple[str, int]],
    mode: str = "dry-run",
    smi_exit: int = 0,
):
    overlay = tmp_path / "overlay"
    overlay.mkdir()
    (overlay / "units.yaml").write_text(
        yaml.safe_dump({"schema": "host_net_units.v1", "units": units})
    )
    fs = tmp_path / "fs"
    for pid, (service, _) in holders.items():
        (fs / "proc" / pid).mkdir(parents=True)
        (fs / "proc" / pid / "cgroup").write_text(f"0::/system.slice/{service}\n")
    processes = "".join(f"{pid}, {CARD}, {mib}\n" for pid, (_, mib) in holders.items())
    host = _Host(processes, smi_exit)
    handler = HandlerNetUnits(run=host, system=lambda: "Linux", sudo=[], fs_root=fs)
    result = handler.handle(
        ModelNetUnitsRequest(
            unit="speech", mode=mode, host_name="pool-a", overlay_root=str(overlay)
        )
    )
    return result, host, fs


UNDECLARED = {"5327": ("chat.service", 19028)}
EMBED = {"13543": ("embed.service", 3420)}


@pytest.mark.parametrize("mode", ["dry-run", "install"])
def test_an_undeclared_server_on_the_card_counts(tmp_path: Path, mode: str) -> None:
    units = {"speech": _unit("speech", 3.0), "embed": _unit("embed", 3.4)}
    result, host, fs = _plan(tmp_path, units, UNDECLARED | EMBED, mode)

    assert (result.status, result.reason) == ("refused", "card-over-budget")
    assert "chat.service 18.6" in result.stderr
    assert not (fs / "etc").exists()
    assert all(call[0] == "nvidia-smi" for call in host.calls)


def test_declared_units_over_the_total_are_refused(tmp_path: Path) -> None:
    units = {"speech": _unit("speech", 12.0), "embed": _unit("embed", 13.0)}
    result, _, _ = _plan(tmp_path, units, {})
    assert result.reason == "card-over-budget"


def test_a_placement_that_fits_is_not_refused(tmp_path: Path) -> None:
    units = {"speech": _unit("speech", 3.0), "embed": _unit("embed", 3.4)}
    result, _, _ = _plan(tmp_path, units, EMBED)
    assert result.status == "success"


def test_an_unread_card_is_refused(tmp_path: Path) -> None:
    result, _, _ = _plan(tmp_path, {"speech": _unit("speech", 3.0)}, {}, smi_exit=9)
    assert result.reason == "card-unreadable"


def test_a_unit_with_no_card_memory_reads_no_card(tmp_path: Path) -> None:
    result, host, _ = _plan(tmp_path, {"speech": _unit("speech", None)}, UNDECLARED)
    assert result.status == "success"
    assert not [call for call in host.calls if call[0] == "nvidia-smi"]
