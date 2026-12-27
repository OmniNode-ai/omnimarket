# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host reconcile compares every registry unit on every lab host (OMN-28581).

Hosts, the installer and ssh are fakes: nothing here installs or restarts anything.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.models.host_installer_registry_units import (
    ModelRegistryUnitsRequest,
    ModelRegistryUnitsResult,
)
from omnimarket.models.model_host_units_sweep import (
    HostUnitState,
    ModelHostUnitRow,
    ModelHostUnitsRead,
    ModelHostUnitsTarget,
)
from omnimarket.nodes.node_host_reconcile_effect.handlers import host_units
from omnimarket.nodes.node_host_reconcile_effect.handlers.adapter_schedule_cli import (
    host_unit_targets,
)

pytestmark = pytest.mark.unit

TICK = "node_x.runtime_tick"
CONTRACT = yaml.safe_dump(
    {
        "host_units_reconcile": {
            "sweeping_role": "desired-publisher",
            "report_to": "orchestrator",
            "excluded_roles": ["launcher"],
            "installable_kinds": ["registry_module_tick"],
            "ssh_connect_timeout_s": 5,
            "read_timeout_s": 60,
            "install_timeout_s": 60,
            "remote_path_prefix": "$HOME/bin",
            "carries_other_work": {"cluster": ["rollout"]},
        },
        "units": {
            name: {
                "platform": "systemd",
                "kind": "registry_module_tick",
                "label": f"onex-{name}",
                "module": TICK,
            }
            for name in ("stale", "equal", "rollout")
        },
    },
    sort_keys=False,
)


def host(name: str) -> ModelHostUnitsTarget:
    return ModelHostUnitsTarget(name=name, names=(name,), routes=(("ssh", name),))


def table(tmp_path: Path, *rows: dict[str, object]) -> dict[str, str]:
    path = tmp_path / "hosts.yaml"
    path.write_text(
        yaml.safe_dump({"hosts": [{"target": r["name"], **r} for r in rows]}),
        encoding="utf-8",
    )
    return {"ONEX_LAB_RUN_HOSTS": str(path)}


def answer(
    digest: str | None = None, **states: tuple[HostUnitState, bool]
) -> ModelHostUnitsRead:
    return ModelHostUnitsRead(
        contract_digest=digest or host_units.contract_digest(CONTRACT),
        rows=tuple(
            ModelHostUnitRow(unit=unit, state=state, installable=ok)
            for unit, (state, ok) in states.items()
        ),
    )


class FakeHosts:
    """One answer per ssh destination; a destination with none is unreachable."""

    def __init__(self, **answers: ModelHostUnitsRead) -> None:
        self.answers = answers
        self.installs: list[tuple[str, str]] = []

    def __call__(
        self, argv: Sequence[str], limit: int
    ) -> subprocess.CompletedProcess[str]:
        target, script = argv[-2], argv[-1]
        if target not in self.answers:
            return subprocess.CompletedProcess(argv, 255, "", "connection refused")
        if "units install" in script:
            unit = script.split("units install ")[1].split()[0]
            self.installs.append((target, unit))
            return subprocess.CompletedProcess(argv, 0, "{}", "")
        out = self.answers[target].model_dump_json()
        return subprocess.CompletedProcess(argv, 0, out + "\n", "")


def sweep(fake: FakeHosts, tmp_path: Path) -> host_units.HostUnitsSweep:
    return host_units.HostUnitsSweep(
        text=CONTRACT,
        root=tmp_path,
        run=fake,
        local_command=["python"],
        local_names=["driver"],
        roots=["/srv/registry"],
    )


STALE: dict[str, tuple[HostUnitState, bool]] = {
    "stale": ("differs", True),
    "equal": ("in_sync", False),
    "rollout": ("differs", True),
}


def test_a_stale_unit_is_installed_an_equal_one_left_and_a_protected_one_only_reported(
    tmp_path: Path,
) -> None:
    fake = FakeHosts(h1=answer(**STALE))

    [report] = sweep(fake, tmp_path).sweep([host("h1")], repair=True)

    assert report.differs == ("stale", "rollout")
    assert report.installed == ("stale",)
    assert report.reported_only == ("rollout",)
    assert report.unread == ()
    assert report.compared == report.declared == 3
    assert fake.installs == [("h1", "stale")]


def test_check_mode_installs_nothing(tmp_path: Path) -> None:
    fake = FakeHosts(h1=answer(**STALE))

    [report] = sweep(fake, tmp_path).sweep([host("h1")], repair=False)

    assert report.differs == ("stale", "rollout")
    assert fake.installs == []


def test_an_unreachable_host_is_unread_and_not_equal(tmp_path: Path) -> None:
    fake = FakeHosts()

    [report] = sweep(fake, tmp_path).sweep([host("h2")], repair=True)

    assert report.unread == ("stale", "equal", "rollout")
    assert report.compared == 0
    assert report.differs == ()
    assert "exited 255" in report.unread_reason
    assert report.needs_report


def test_a_host_on_another_contract_is_never_equal_and_never_installed(
    tmp_path: Path,
) -> None:
    fake = FakeHosts(h1=answer("older", **STALE))

    [report] = sweep(fake, tmp_path).sweep([host("h1")], repair=True)

    assert report.unread == ("equal",)
    assert report.differs == ("stale", "rollout")
    assert fake.installs == []


OFF: dict[str, object] = {
    "name": "off",
    "available": False,
    "unavailable_reason": "parked",
}


def test_every_available_lab_host_is_compared(tmp_path: Path) -> None:
    policy, _ = host_units.load_policy(CONTRACT)
    environ = table(
        tmp_path,
        {"name": "mac", "roles": ["launcher"], "cap": 0},
        OFF,
        {"name": "h1"},
        {"name": "h2", "roles": ["desired-publisher"]},
    )

    targets, sweeper, _ = host_unit_targets(policy, environ)
    reports = sweep(FakeHosts(h1=answer(**STALE)), tmp_path).sweep(
        targets, repair=False
    )

    assert [r.host for r in reports] == ["h1", "h2"]
    assert sweeper == "h2"


def test_the_message_names_the_units_compared_and_the_stale_ones(
    tmp_path: Path,
) -> None:
    [report] = sweep(FakeHosts(h1=answer(**STALE)), tmp_path).sweep(
        [host("h1")], repair=False
    )

    row = host_units.message_row(
        report, to="orchestrator", at=datetime(2026, 1, 1, tzinfo=UTC)
    )

    assert " | MSG | from=onex-host-reconcile | to=orchestrator |" in row
    assert "units_declared=3 | units_compared=3" in row
    assert "differs=stale,rollout" in row


def test_the_local_read_compares_each_unit_and_holds_back_what_must_not_restart(
    tmp_path: Path,
) -> None:
    home, root = tmp_path / "home", tmp_path / "root"
    units = home / ".config/systemd/user"
    units.mkdir(parents=True)
    for name in ("stale", "rollout"):
        (units / f"onex-{name}.service").write_text("[Service]\n", encoding="utf-8")
        record = root / ".onex_state" / name / f"{name}.installed.json"
        record.parent.mkdir(parents=True)
        record.write_text(json.dumps({"project_is_canonical": True}), encoding="utf-8")

    def installer(request: ModelRegistryUnitsRequest) -> ModelRegistryUnitsResult:
        assert request.mode == "status"
        return ModelRegistryUnitsResult(
            unit=request.unit,
            mode="status",
            status="failure",
            exit_code=1,
            stdout="UNIT DIFFERS FROM RENDER x\n",
        )

    read = host_units.read_units(
        root, home, CONTRACT, installer, lambda spec: spec, "linux"
    )

    seen = {r.unit: (r.state, r.installable) for r in read.rows}
    assert seen == {
        "stale": ("differs", True),
        "equal": ("not_installed", False),
        "rollout": ("differs", False),
    }


def test_the_installer_is_never_run_for_a_protected_unit(tmp_path: Path) -> None:
    def installer(request: ModelRegistryUnitsRequest) -> ModelRegistryUnitsResult:
        raise AssertionError("a protected unit reached the installer")

    done = host_units.install_unit(tmp_path, tmp_path, "rollout", CONTRACT, installer)

    assert done.exit_code == 2
    assert "carries other work" in done.stderr


def test_the_contract_protects_every_long_running_unit_and_names_only_real_ones() -> (
    None
):
    policy, units = host_units.load_policy(host_units.contract_text())

    long_running = {
        name
        for name, spec in units.items()
        if spec.get("service_type") == "simple" or spec.get("kill_mode") == "process"
    }
    assert long_running <= policy.protected
    named = {n for names in policy.carries_other_work.values() for n in names}
    assert named <= set(units)
    assert "k3s-agent-systemd" in policy.protected


def test_a_table_without_roles_still_has_one_sweeping_host(tmp_path: Path) -> None:
    policy, _ = host_units.load_policy(CONTRACT)
    environ = table(tmp_path, OFF, {"name": "h1"}, {"name": "h2"})

    _, sweeper, _ = host_unit_targets(policy, environ)

    assert sweeper == "h1"
