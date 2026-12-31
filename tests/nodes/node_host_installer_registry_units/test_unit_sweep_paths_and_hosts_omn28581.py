# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The unit sweep reads by resolved registry root and reports a declared unit a host lacks (OMN-28581).

Hosts, the installer and uv are fakes: nothing here installs or restarts anything.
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
    ModelHostUnitRow,
    ModelHostUnitsRead,
    ModelHostUnitsReport,
    ModelHostUnitsTarget,
)
from omnimarket.nodes.node_host_reconcile_effect import runtime_host_units
from omnimarket.nodes.node_host_reconcile_effect.handlers import (
    handler_host_reconcile_effect as host_units,
)
from tests.nodes.node_host_installer_registry_units import (
    test_reconcile_every_unit_omn28381 as every_unit,
)

pytestmark = pytest.mark.unit

TICK = "node_x.runtime_tick"
UNITS = {
    "everywhere": {"hosts": ["every"]},
    "by-name": {"hosts": ["h1"]},
    "elsewhere": {"hosts": ["h9"]},
    "guarded": {"hosts": ["every"]},
    "undeclared": {},
}


def contract(prefix: str = "$HOME/bin") -> str:
    return yaml.safe_dump(
        {
            "host_units_reconcile": {
                "sweeping_role": "desired-publisher",
                "report_to": "orchestrator",
                "excluded_roles": ["launcher"],
                "installable_kinds": ["registry_module_tick"],
                "ssh_connect_timeout_s": 5,
                "read_timeout_s": 60,
                "install_timeout_s": 60,
                "remote_path_prefix": prefix,
                "carries_other_work": {"cluster": ["guarded"]},
            },
            "units": {
                name: {
                    "platform": "systemd",
                    "kind": "registry_module_tick",
                    "label": f"onex-{name}",
                    "module": TICK,
                    **extra,
                }
                for name, extra in UNITS.items()
            },
        },
        sort_keys=False,
    )


CONTRACT = contract()


def lacking(digest: str = "", *, installable: bool = True) -> ModelHostUnitsRead:
    """A host that has none of the units."""
    return ModelHostUnitsRead(
        contract_digest=digest or host_units.contract_digest(CONTRACT),
        rows=tuple(
            ModelHostUnitRow(
                unit=unit,
                state="not_installed",
                installable=installable and unit != "guarded",
            )
            for unit in UNITS
        ),
    )


class FakeHost:
    def __init__(self, read: ModelHostUnitsRead) -> None:
        self.read = read
        self.installs: list[str] = []

    def __call__(
        self, argv: Sequence[str], limit: int
    ) -> subprocess.CompletedProcess[str]:
        if "units install" in argv[-1]:
            self.installs.append(
                argv[-1].split("units install ")[1].split(" --omni")[0]
            )
            return subprocess.CompletedProcess(argv, 0, "{}", "")
        return subprocess.CompletedProcess(argv, 0, self.read.model_dump_json(), "")


def report_of(
    fake: host_units.Runner, root: Path, *, repair: bool
) -> ModelHostUnitsReport:
    sweep = host_units.HostUnitsSweep(
        text=CONTRACT,
        root=root,
        run=fake,
        local_command=["python"],
        local_names=["driver"],
        roots=["/srv/registry"],
        reach=["h1"],
    )
    target = ModelHostUnitsTarget(name="h1", names=("h1",), routes=(("ssh", "h1"),))
    return sweep.host(target, repair=repair)


def test_a_declared_unit_a_host_lacks_is_reported_missing(tmp_path: Path) -> None:
    fake = FakeHost(lacking())

    report = report_of(fake, tmp_path, repair=False)

    assert report.missing == ("everywhere", "by-name", "guarded")
    assert fake.installs == []
    row = host_units.message_row(
        report, to="orchestrator", at=datetime(2026, 1, 1, tzinfo=UTC)
    )
    assert " | missing=everywhere,by-name,guarded |" in row
    assert "3 missing" in row


def test_repair_installs_a_missing_unit_where_declared_but_never_a_guarded_one(
    tmp_path: Path,
) -> None:
    fake = FakeHost(lacking())

    report = report_of(fake, tmp_path, repair=True)

    assert fake.installs == [
        "everywhere --host-name h1",
        "by-name --host-name h1",
    ]
    assert report.installed == ("everywhere", "by-name")
    assert report.reported_only == ("guarded",)


@pytest.mark.parametrize(
    "read",
    [lacking("another-contract"), lacking(installable=False)],
    ids=["another-contract", "host-refuses"],
)
def test_a_missing_unit_is_only_reported_unless_both_sides_allow(
    tmp_path: Path, read: ModelHostUnitsRead
) -> None:
    fake = FakeHost(read)

    report = report_of(fake, tmp_path, repair=True)

    assert fake.installs == []
    assert report.missing == ("everywhere", "by-name", "guarded")
    assert report.reported_only == ("everywhere", "by-name", "guarded")


def test_the_host_read_allows_installing_only_a_declared_absent_unit(
    tmp_path: Path,
) -> None:
    home, root = tmp_path / "home", tmp_path / "root"
    held = root / ".onex_state/by-name/by-name.installed.json"
    held.parent.mkdir(parents=True)
    held.write_text(json.dumps({"held": True}), encoding="utf-8")

    def installer(request: ModelRegistryUnitsRequest) -> ModelRegistryUnitsResult:
        raise AssertionError("an absent unit has no status to read")

    read = host_units.read_units(
        root, home, CONTRACT, installer, lambda spec: spec, "linux"
    )

    assert {r.unit: r.installable for r in read.rows} == {
        "everywhere": True,
        "by-name": False,
        "elsewhere": True,
        "guarded": False,
        "undeclared": False,
    }


def test_the_host_installs_a_declared_absent_unit_under_its_row_name(
    tmp_path: Path,
) -> None:
    seen: list[ModelRegistryUnitsRequest] = []

    def installer(request: ModelRegistryUnitsRequest) -> ModelRegistryUnitsResult:
        seen.append(request)
        return ModelRegistryUnitsResult(
            unit=request.unit, mode="install", status="success", exit_code=0
        )

    done = host_units.install_unit(
        tmp_path, tmp_path, "everywhere", CONTRACT, installer, host_name="h1"
    )
    refused = host_units.install_unit(
        tmp_path, tmp_path, "undeclared", CONTRACT, installer, host_name="h1"
    )

    assert done.exit_code == 0
    assert [(r.unit, r.host_name, r.ledger_host_name) for r in seen] == [
        ("everywhere", "h1", "h1")
    ]
    assert refused.exit_code == 2
    assert "no install record" in refused.stderr


def test_a_present_unit_without_a_record_is_still_held_back(tmp_path: Path) -> None:
    units = tmp_path / ".config/systemd/user"
    units.mkdir(parents=True)
    (units / "onex-everywhere.service").write_text("[Service]\n", encoding="utf-8")

    def installer(request: ModelRegistryUnitsRequest) -> ModelRegistryUnitsResult:
        raise AssertionError("a unit with no record reached the installer")

    done = host_units.install_unit(
        tmp_path, tmp_path, "everywhere", CONTRACT, installer
    )

    assert done.exit_code == 2


def test_a_linked_registry_root_is_read_by_its_resolved_path(tmp_path: Path) -> None:
    real = tmp_path / "data" / "registry"
    (real / "omnimarket").mkdir(parents=True)
    linked = tmp_path / "linked"
    linked.symlink_to(real)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_uv = bin_dir / "uv"
    fake_uv.write_text('#!/bin/sh\nfor a; do last=$a; done\necho "$last"\n', "utf-8")
    fake_uv.chmod(0o755)
    policy, _ = host_units.load_policy(contract(str(bin_dir)))

    line = host_units.remote_script([str(linked)], policy, ["read"])
    done = subprocess.run(
        ["bash", "-c", line], capture_output=True, text=True, check=True
    )

    assert done.stdout.strip() == str(real.resolve())


def test_the_sweeping_host_reads_itself_by_its_resolved_root(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    linked = tmp_path / "linked"
    linked.symlink_to(real)
    seen: list[str] = []

    def run(argv: Sequence[str], limit: int) -> subprocess.CompletedProcess[str]:
        seen.append(argv[-1])
        return subprocess.CompletedProcess(argv, 0, lacking().model_dump_json(), "")

    sweep = host_units.HostUnitsSweep(
        text=CONTRACT,
        root=linked,
        run=run,
        local_command=["python"],
        local_names=["h1"],
        roots=[],
    )
    sweep.host(ModelHostUnitsTarget(name="h1", names=("h1",), routes=()), repair=False)

    assert seen == [str(real.resolve())]


def test_the_reconcile_writes_a_msg_for_a_host_that_only_lacks_a_declared_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = "overlay-store-refresh-systemd"

    class Lacking(every_unit.Recorded):
        def __call__(
            self, argv: Sequence[str], limit: int
        ) -> subprocess.CompletedProcess[str]:
            read = ModelHostUnitsRead(
                contract_digest=host_units.contract_digest(host_units.contract_text()),
                rows=tuple(
                    ModelHostUnitRow(
                        unit=unit,
                        state="not_installed" if unit == gone else "in_sync",
                    )
                    for unit in every_unit.REAL_UNITS
                ),
            )
            return subprocess.CompletedProcess(argv, 0, read.model_dump_json(), "")

    monkeypatch.setattr(every_unit, "Recorded", Lacking)

    _, msgs, said = every_unit.reconcile(tmp_path, monkeypatch)

    assert len(msgs) == 2
    assert all(" | differs=none | " in m and f" | missing={gone} |" in m for m in msgs)
    assert any(
        line.startswith("unit sweep h1:") and "missing=1" in line for line in said
    )


def test_the_host_verb_passes_the_row_name_to_the_installer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[ModelRegistryUnitsRequest] = []

    class Installer:
        def handle(
            self, request: ModelRegistryUnitsRequest
        ) -> ModelRegistryUnitsResult:
            seen.append(request)
            return ModelRegistryUnitsResult(
                unit=request.unit, mode="install", status="success", exit_code=0
            )

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(host_units, "contract_text", lambda: CONTRACT)
    monkeypatch.setattr(runtime_host_units, "HandlerRegistryUnits", Installer)
    monkeypatch.setattr(
        host_units, "read_reach", lambda *_a, **_k: (frozenset({"h1"}), "")
    )
    table = tmp_path / "hosts.yaml"
    table.write_text("hosts: [{name: h1, target: h1}]\n", encoding="utf-8")
    monkeypatch.setenv("ONEX_LAB_RUN_HOSTS", str(table))

    code = runtime_host_units.main(
        ["install", "everywhere", "--host-name", "h1", "--omni-home", str(tmp_path)]
    )

    assert code == 0
    assert [r.host_name for r in seen] == ["h1"]


def test_the_units_contract_declares_hosts_for_every_lab_host_units() -> None:
    policy, units = host_units.load_policy(host_units.contract_text())

    declared = {name for name, spec in units.items() if spec.get("hosts")}

    assert declared == {
        "overlay-store-refresh-systemd",
        "lane-closeout-sweep-systemd",
        "ledger-host-mirror-systemd",
        "lane-ctx-ledger-dedupe",
        "host-disk-writers-systemd",
    }
    assert all(units[name]["hosts"] == ["every"] for name in declared)
    assert not declared & policy.protected
