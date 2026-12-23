# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The needrestart unit installer: the package upgrade never restarts the lab k3s agent (OMN-27589 AC13)."""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import Sequence
from pathlib import Path

from omnimarket.nodes.node_host_installer_needrestart_units.models.model_needrestart_units import (
    ModelNeedrestartUnitsRequest,
    Runner,
)
from omnimarket.nodes.node_host_installer_needrestart_units.node import (
    NodeHostInstallerNeedrestartUnits,
)
from omnimarket.nodes.node_host_installer_needrestart_units.runtime_needrestart_units import (
    command_runner,
    host_wiring,
    installer_container,
    load_declarations,
)

TARGET = "etc/needrestart/conf.d/onex-k3s-agent.conf"

# Load the file the way needrestart does, then ask which override covers a service.
PERL_ORACLE = r"""
our %nrconf = (override_rc => {});
my $file = shift;
local $/;
open(my $in, '<', $file) or die "$file: $!";
eval <$in>;
die $@ if $@;
for my $service (@ARGV) {
    my @values = map { $nrconf{override_rc}{$_} }
        grep { $service =~ /$_/ } keys %{ $nrconf{override_rc} };
    print "$service=", (@values ? join(',', @values) : 'default'), "\n";
}
print "settings=", scalar(keys %{ $nrconf{override_rc} }), "\n";
"""


class Recorder:
    """Runs each command for real and remembers its argv."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        return command_runner(60)(argv)


def _node(
    root: Path, runner: Runner | None = None
) -> NodeHostInstallerNeedrestartUnits:
    wiring = host_wiring(root, sudo=(), runner=runner)
    return NodeHostInstallerNeedrestartUnits(asyncio.run(installer_container(wiring)))


def _install(root: Path, runner: Recorder) -> tuple[str, bool, str]:
    handler = _node(root, runner)
    result = handler.handle(
        ModelNeedrestartUnitsRequest(unit="k3s-agent-needrestart", mode="install")
    )
    return result.status, result.changed, result.stderr


def test_install_writes_one_setting_that_needrestart_reads_as_never_restart_the_agent(
    tmp_path: Path,
) -> None:
    status, changed, stderr = _install(tmp_path, Recorder())
    assert (status, changed) == ("success", True), stderr
    target = tmp_path / TARGET
    assert target.stat().st_mode & 0o777 == 0o644

    read = subprocess.run(
        [
            "perl",
            "-e",
            PERL_ORACLE,
            str(target),
            "onex-k3s-agent.service",
            "onex-k3s-agent-helper.service",
            "ssh.service",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert read.stdout.splitlines() == [
        "onex-k3s-agent.service=0",
        "onex-k3s-agent-helper.service=default",
        "ssh.service=default",
        "settings=1",
    ]


def test_a_rerun_changes_nothing_and_no_run_touches_a_service(tmp_path: Path) -> None:
    first = Recorder()
    assert _install(tmp_path, first)[:2] == ("success", True)
    before = (tmp_path / TARGET).stat()

    second = Recorder()
    assert _install(tmp_path, second)[:2] == ("success", False)
    after = (tmp_path / TARGET).stat()

    assert second.calls == []
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    assert not any("systemctl" in arg for call in first.calls for arg in call)


def test_install_repairs_a_drifted_file(tmp_path: Path) -> None:
    target = tmp_path / TARGET
    target.parent.mkdir(parents=True)
    target.write_text("# drifted\n", encoding="utf-8")
    assert _install(tmp_path, Recorder())[:2] == ("success", True)
    assert "onex-k3s-agent" in target.read_text(encoding="utf-8")


def test_a_write_the_read_back_does_not_find_is_a_failure(tmp_path: Path) -> None:
    def silent(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(argv), 0, "", "")

    handler = _node(tmp_path, silent)
    result = handler.handle(
        ModelNeedrestartUnitsRequest(unit="k3s-agent-needrestart", mode="install")
    )
    assert result.status == "failure"
    assert "read back" in result.stderr


def test_status_and_dry_run_write_nothing(tmp_path: Path) -> None:
    handler = _node(tmp_path)
    for mode, code in (("dry-run", 0), ("status", 1)):
        result = handler.handle(
            ModelNeedrestartUnitsRequest(unit="k3s-agent-needrestart", mode=mode)
        )
        assert result.exit_code == code, result.stderr
        assert result.changed is False
    assert not (tmp_path / "etc").exists()


def test_the_node_contract_declares_the_file_and_its_on_demand_command() -> None:
    contract = load_declarations()
    assert contract["name"] == "node_host_installer_needrestart_units"
    assert contract["units"]["k3s-agent-needrestart"]["path"] == f"/{TARGET}"
    command = contract["runtime_dispatch"]["on_demand"]["command"]
    assert "omnimarket.nodes.node_host_installer_needrestart_units" in command
    assert "event_bus" not in contract
