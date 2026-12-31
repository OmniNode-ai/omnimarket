# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A merged change to a host unit is read as different and installed on the hosts in reach (OMN-28581).

The installer and its contract are real; the service manager, ssh and the hosts are fakes, so nothing
here installs or restarts anything. The old unit texts are invented: each is the real render with the
lines a merge added taken out again.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import shlex
import socket
import subprocess
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers import rules_overlay_root_declared as rules
from omnimarket.handlers.ledger_row_grammar import row_refusals
from omnimarket.handlers.overlay_keys import resolve_lab_hosts_table
from omnimarket.handlers.overlay_store.store_in_memory import (
    InMemoryOverlayStore,
)
from omnimarket.models.host_installer_registry_units import (
    ModelRegistryUnitsRequest,
    ModelRegistryUnitsResult,
)
from omnimarket.models.model_host_units_sweep import (
    ModelHostUnitRow,
    ModelHostUnitsRead,
    ModelHostUnitsTarget,
)
from omnimarket.models.overlay_keys.model_overlay_documents import (
    ModelLabHostRow,
    ModelLabHostsTable,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
    read_previous,
)
from omnimarket.nodes.node_host_reconcile_effect import (
    runtime_host_units as host_units_tick,
)
from omnimarket.nodes.node_host_reconcile_effect.handlers import (
    handler_host_reconcile_effect as host_units,
)
from omnimarket.nodes.node_host_reconcile_effect.handlers.adapter_schedule_cli import (
    host_unit_targets,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units_systemd import (
    HANDLER,
    LINUX_PYTHON,
    Recorder,
    make_checkout,
)
from tests.test_host_reconcile_effect import setup_workspace

pytestmark = pytest.mark.unit

TEXT = host_units.contract_text()
POLICY, UNITS = host_units.load_policy(TEXT)
C15 = "c15-chain-canary-check-systemd"
C28 = "c28-consumer-flow-check-systemd"
PROBE = "review-gate-context-probe-systemd"
ROLLOUTS = ("lab-rollout", "stability-rollout")
STALE_OF_31_DECEMBER = (C15, C28, *ROLLOUTS, PROBE)
HOST = "h1"
EVERY_HOST = {n for n, s in UNITS.items() if "every" in (s.get("hosts") or ())}


@pytest.fixture(autouse=True)
def linux_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{HANDLER}.interpreter_present", lambda path: path == LINUX_PYTHON
    )
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )
    monkeypatch.delenv("ONEX_PR_WATCHER_SERVE_HOST", raising=False)
    monkeypatch.delenv("ONEX_SKILL_OVERLAY_ROOTS", raising=False)


class Lab:
    """One fake lab host named h1 with a registry root, a home and the real installer."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root, self.home = tmp_path / "omni", tmp_path / "home"
        self.home.mkdir(parents=True)
        self.root.mkdir(parents=True)
        _canonical_checkout(self.root / "omnimarket")
        monkeypatch.setenv("HOME", str(self.home))
        self.row = ModelLabHostRow.model_validate(
            {
                "name": HOST,
                "target": HOST,
                "clones": [
                    {
                        "repo": rules.OVERLAYS_REPO,
                        "ref": rules.OVERLAYS_REF,
                        "path": "$OMNI_HOME/declared-root",
                    }
                ],
            }
        )
        self.table = ModelLabHostsTable(hosts=(self.row,))
        self.declared = str(
            rules.declared_overlay_root(
                self.table.model_dump(mode="json"), HOST, self.root
            )
        )
        self.service_manager = Recorder()
        self.installer_calls: list[tuple[str, str]] = []
        self.install_exit: int | None = None
        self.reach: frozenset[str] = frozenset({HOST})
        monkeypatch.setattr(
            host_units, "read_reach", lambda *_a, **_k: (self.reach, "")
        )

    def installer_class(self, **kwargs: object) -> object:
        """The installer the units module builds; ``hosts`` is what it was given."""
        lab = self

        class Installer:
            def handle(
                self, request: ModelRegistryUnitsRequest
            ) -> ModelRegistryUnitsResult:
                lab.installer_calls.append((request.mode, request.unit))
                loader = kwargs.get("hosts", resolve_lab_hosts_table)
                return HandlerRegistryUnits(lab.service_manager, hosts=loader).handle(
                    request
                )

        return Installer()

    def run(self, argv: Sequence[str], limit: int) -> subprocess.CompletedProcess[str]:
        """The host's side of one sweep call, run in process."""
        words = list(argv[1:])
        # The units every host must carry are missing here too; their install is not what a case is about.
        if words[0] == "install" and words[1] in EVERY_HOST:
            return subprocess.CompletedProcess(argv, 0, "{}", "")
        if words[0] == "install" and self.install_exit is not None:
            return subprocess.CompletedProcess(argv, self.install_exit, "", "boom")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = host_units.host_verb(
                words,
                self.installer_class,
                lambda spec: spec,
                "linux",
            )
        return subprocess.CompletedProcess(argv, code, out.getvalue(), "")

    def sweep(self, **extra: object) -> host_units.HostUnitsSweep:
        return host_units.HostUnitsSweep(
            **{
                "text": TEXT,
                "root": self.root,
                "run": self.run,
                "local_command": ["units"],
                "local_names": [HOST],
                "roots": [],
                "reach": self.reach,
                "revision": "a" * 40,
                **extra,
            }
        )

    def target(self) -> ModelHostUnitsTarget:
        environ = {"ONEX_LAB_RUN_HOSTS": str(self._table_file())}
        targets, _, _ = host_unit_targets(POLICY, environ)
        return targets[0]

    def _table_file(self) -> Path:
        path = self.root.parent / "hosts.yaml"
        path.write_text(
            yaml.safe_dump(
                {"hosts": [self.row.model_dump(mode="json", exclude_none=True)]}
            ),
            encoding="utf-8",
        )
        return path

    def install_old(
        self,
        unit: str,
        *drop: str,
        replace: tuple[str, str] | None = None,
        **inputs: str,
    ) -> Path:
        """Write ``unit`` as an older merge rendered it: the real render without the ``drop`` variables."""
        spec = UNITS[unit]
        request = ModelRegistryUnitsRequest(
            unit=unit,
            mode="dry-run",
            home=str(self.home),
            registry_root=str(self.root),
            host_name=HOST,
            ledger_host_name=HOST,
            workspace_config_root=str(self.root / "config"),
            **inputs,
        )
        handler = HandlerRegistryUnits(self.service_manager, hosts=lambda: self.table)
        service, timer = handler.render_systemd(
            request,
            spec,
            self.root / "omnimarket",
            "/usr/bin/uv",
            LINUX_PYTHON,
        )
        for name in drop:
            service, count = re.subn(rf' "{name}=[^"]*"|"{name}=[^"]*" ?', "", service)
            assert count, f"{unit}: the render holds no {name} to take out"
        if replace:
            assert replace[0] in service, f"{unit}: the render holds no {replace[0]}"
            service = service.replace(*replace)
        directory = self.home / ".config/systemd/user"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"{spec['label']}.timer").write_text(timer, encoding="utf-8")
        path = directory / f"{spec['label']}.service"
        path.write_text(service, encoding="utf-8")
        state = self.root / spec["state_directory"]
        state.mkdir(parents=True, exist_ok=True)
        (state / f"{unit}.installed.json").write_text(
            json.dumps({"project_is_canonical": True, "label": spec["label"]}),
            encoding="utf-8",
        )
        return path


def _canonical_checkout(path: Path) -> None:
    """A clone that carries each case's entry file and no lock, so an install builds no environment."""
    make_checkout(path)
    for unit in (*STALE_OF_31_DECEMBER, *sorted(EVERY_HOST)):
        if entry := UNITS[unit].get("entry_file"):
            (path / entry).parent.mkdir(parents=True, exist_ok=True)
            (path / entry).write_text("", encoding="utf-8")


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Lab:
    return Lab(tmp_path, monkeypatch)


def stale_c15(lab: Lab) -> Path:
    return lab.install_old(C15, "ONEX_SKILL_OVERLAY_ROOTS")


def test_unit_change_installs_a_new_variable_and_keeps_the_old_file(lab: Lab) -> None:
    path = stale_c15(lab)
    old = path.read_text(encoding="utf-8")

    report = lab.sweep().host(lab.target(), repair=True)

    assert C15 in report.differs, (
        f"planted new-variable: not read as different {report}"
    )
    assert C15 in report.installed, f"planted new-variable: no install {report}"
    assert ("install", C15) in lab.installer_calls
    assert f"ONEX_SKILL_OVERLAY_ROOTS={lab.declared}" in path.read_text("utf-8")
    kept, manifest = read_previous(lab.root / UNITS[C15]["state_directory"], C15)
    assert manifest
    assert old in [p.read_text("utf-8") for p in kept.glob("*") if p.is_file()]


def test_unit_change_installs_the_five_units_of_31_december_read_as_stale(
    lab: Lab,
) -> None:
    lab.install_old(C15, "ONEX_SKILL_OVERLAY_ROOTS")
    lab.install_old(C28, "ONEX_SKILL_OVERLAY_ROOTS")
    for unit in ROLLOUTS:
        lab.install_old(unit, replace=("LAB_ROLLOUT_ROLL_WINDOW=", "OLD_ROLL_WINDOW="))
    lab.install_old(
        PROBE, replace=("OMNIBASE_PATH=", "OLD_PATH="), watcher_serve_host=HOST
    )

    report = lab.sweep().host(lab.target(), repair=False)

    assert set(STALE_OF_31_DECEMBER) <= set(report.differs), (
        report.differs,
        report.unread_details,
    )


def test_unit_change_installs_nothing_for_an_ordered_step(lab: Lab) -> None:
    for unit in ROLLOUTS:
        lab.install_old(unit, replace=("LAB_ROLLOUT_ROLL_WINDOW=", "OLD_ROLL_WINDOW="))
    lab.install_old(
        PROBE, replace=("OMNIBASE_PATH=", "OLD_PATH="), watcher_serve_host=HOST
    )

    report = lab.sweep().host(lab.target(), repair=True)

    assert {*ROLLOUTS, PROBE} <= set(report.reported_only), (
        f"planted ordered-step: {report}"
    )
    assert not [c for c in lab.installer_calls if c[0] == "install"], (
        "planted ordered-step: installer called"
    )


def test_unit_change_installs_nothing_when_an_input_is_missing_and_names_it(
    lab: Lab,
) -> None:
    lab.install_old(PROBE, "ONEX_PR_WATCHER_SERVE_HOST", watcher_serve_host=HOST)

    report = lab.sweep().host(lab.target(), repair=True)

    assert PROBE in report.unread, f"planted missing-input: {report}"
    assert f"{PROBE}:input_missing: watcher_serve_host" in report.unread_details, (
        "planted missing-input: not named"
    )
    assert ("install", PROBE) not in lab.installer_calls


def test_unit_change_installs_nothing_on_a_host_outside_the_reach(lab: Lab) -> None:
    path = stale_c15(lab)
    old = path.read_text(encoding="utf-8")
    lab.reach = frozenset({"another"})

    report = lab.sweep(reach=lab.reach).host(lab.target(), repair=True)

    assert C15 in report.differs
    assert C15 in report.reported_only, "planted out-of-reach: not only reported"
    assert report.installed == (), "planted out-of-reach: installed"
    assert report.reach == "not_in_reach"
    assert path.read_text(encoding="utf-8") == old, "planted out-of-reach: unit touched"


def test_unit_change_installs_nothing_without_a_reach_record_and_says_so(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    stale_c15(lab)
    monkeypatch.undo()
    monkeypatch.setenv("HOME", str(lab.home))
    reach, note = host_units.read_reach({}, store=InMemoryOverlayStore())

    assert reach == frozenset(), "planted no-record: a reach appeared"
    assert "host_units_reach" in note, "planted no-record: not said by name"
    assert "install_hosts" in note, "planted no-record: key not named"

    report = lab.sweep(reach=reach, reach_note=note).host(lab.target(), repair=True)

    assert report.installed == (), "planted no-record: installed"
    assert report.install_failed == (), "planted no-record: tried"
    assert report.reach == note
    assert not [c for c in lab.installer_calls if c[0] == "install"]


def test_unit_change_installs_that_fail_give_one_alarm_with_the_way_back(
    lab: Lab, tmp_path: Path
) -> None:
    stale_c15(lab)
    lab.install_exit = 1
    sent: list[str] = []

    for _ in range(2):
        report = lab.sweep().host(lab.target(), repair=True)
        assert report.install_failed == (C15,), report
        host_units.send_failure_alarms(
            lab.root,
            report,
            units=UNITS,
            report_to="orchestrator",
            digest="d",
            at=datetime(2026, 1, 1, tzinfo=UTC),
            append=lambda row: sent.append(row) or "",
        )

    assert len(sent) == 1, f"planted failed-install: {len(sent)} alarms"
    [row] = sent
    for cell in (
        f"unit={C15}",
        f"host={HOST}",
        f"revision={'a' * 40}",
        f"way_back=onex-host-install-units {C15} --rollback",
        "owner=orchestrator",
    ):
        assert cell in row, f"planted failed-install: alarm lacks {cell}"
    assert row_refusals(row) == []


def test_unit_change_installs_an_alarm_again_when_it_was_not_delivered(
    lab: Lab,
) -> None:
    stale_c15(lab)
    lab.install_exit = 1
    report = lab.sweep().host(lab.target(), repair=True)
    sent: list[str] = []

    def send(answer: str) -> list[str]:
        return host_units.send_failure_alarms(
            lab.root,
            report,
            units=UNITS,
            report_to="orchestrator",
            digest="d",
            at=datetime(2026, 1, 1, tzinfo=UTC),
            append=lambda row: sent.append(row) or answer,
        )

    first = send("ledger refused")
    second = send("")

    assert first == ["ledger refused"]
    assert second == []
    assert len(sent) == 2


def test_unit_change_installs_nothing_on_a_host_whose_contract_differs(
    lab: Lab,
) -> None:
    stale_c15(lab)
    base = lab.run

    def older(argv: Sequence[str], limit: int) -> subprocess.CompletedProcess[str]:
        done = base(argv, limit)
        if argv[1] != "read":
            return done
        read = ModelHostUnitsRead.model_validate_json(done.stdout.splitlines()[-1])
        return subprocess.CompletedProcess(
            argv,
            0,
            read.model_copy(update={"contract_digest": "old"}).model_dump_json(),
            "",
        )

    report = lab.sweep(run=older).host(lab.target(), repair=True)

    assert C15 in report.differs
    assert report.installed == (), "planted contract-digest: installed"
    assert ("install", C15) not in lab.installer_calls, (
        "planted contract-digest: installer called"
    )


def test_unit_change_installs_the_declared_root_over_a_stale_override(lab: Lab) -> None:
    old_root = str(lab.root / "old-root")
    path = lab.install_old(
        C15,
        "ONEX_WORKSPACE_CONFIG_ROOT",
        replace=(
            f"ONEX_SKILL_OVERLAY_ROOTS={lab.declared}",
            f"ONEX_SKILL_OVERLAY_ROOTS={old_root}",
        ),
    )
    path.write_text(
        path.read_text("utf-8").replace(
            '"OMNIBASE_PATH=',
            f'"ONEX_WORKSPACE_CONFIG_ROOT={lab.root / "config"}" "OMNIBASE_PATH=',
        ),
        encoding="utf-8",
    )

    report = lab.sweep().host(lab.target(), repair=True)

    assert C15 in report.installed, report
    assert f"ONEX_SKILL_OVERLAY_ROOTS={lab.declared}" in path.read_text("utf-8")
    assert (
        f"{C15}:overlays_root(lab_hosts_table!=installed_unit_file)"
        in report.input_differences
    )
    row = host_units.message_row(
        report, to="orchestrator", at=datetime(2026, 1, 1, tzinfo=UTC)
    )
    assert old_root not in row
    assert lab.declared not in row
    assert row_refusals(row) == []


def test_unit_change_installs_keep_the_old_override_when_the_table_declares_no_clone(
    lab: Lab,
) -> None:
    lab.install_old(C15)
    bare = lab.row.model_copy(update={"clones": ()})
    request, _ = host_units.declared_rerender(
        lab.root,
        C15,
        lab.home,
        UNITS,
        host_units.declared_inputs(bare.model_dump(mode="json"), HOST, lab.root),
    )

    assert request.path_overrides == {"ONEX_SKILL_OVERLAY_ROOTS": lab.declared}


def test_unit_change_installs_nothing_when_the_host_table_is_unread(
    lab: Lab,
) -> None:
    stale_c15(lab)

    done = lab.run(
        [
            "units",
            "read",
            "--host-name",
            HOST,
            "--host-row",
            "cut{",
            "--omni-home",
            str(lab.root),
        ],
        1,
    )
    rows = {
        r.unit: r
        for r in ModelHostUnitsRead.model_validate_json(
            done.stdout.splitlines()[-1]
        ).rows
    }

    assert (rows[C15].state, rows[C15].detail) == ("unread", "host_table_unread")


@pytest.mark.parametrize(
    ("reach", "unit", "why"),
    [
        (frozenset({"another"}), C15, "not in the install reach"),
        (frozenset({HOST}), "lab-rollout", "carries other work"),
    ],
)
def test_unit_change_installs_are_refused_on_the_target_host_too(
    lab: Lab, reach: frozenset[str], unit: str, why: str
) -> None:
    lab.install_old(C15)
    lab.reach = reach

    done = lab.run(
        ["units", "install", unit, "--host-name", HOST, "--omni-home", str(lab.root)], 1
    )

    assert done.returncode == 2
    assert why in done.stdout
    assert ("install", unit) not in lab.installer_calls


def _landing_or_gate_units() -> set[str]:
    """Every unit whose module lies in a landing or review gate node."""
    return {
        name
        for name, spec in load_units().items()
        if re.search(
            r"^omnimarket\.nodes\.node_\w*(landing|review_gate|review_gateway)",
            str(spec.get("module") or ""),
        )
    }


def test_unit_change_installs_never_reach_a_landing_or_review_gate_unit() -> None:
    ordered = set(POLICY.carries_other_work["ordered_steps"])

    assert _landing_or_gate_units() - ordered == set(), (
        "a landing or review gate unit is outside ordered_steps"
    )
    assert ordered <= set(UNITS)
    assert {UNITS[name]["platform"] for name in ordered} == {"systemd", "launchd"}


def test_unit_change_installs_names_every_host_row_it_reads(tmp_path: Path) -> None:
    path = tmp_path / "hosts.yaml"
    path.write_text(
        yaml.safe_dump(
            {"hosts": [{"name": "h1", "target": "h1"}, {"name": "h2", "target": "h2"}]}
        ),
        encoding="utf-8",
    )
    seen: list[str] = []

    def run(argv: Sequence[str], limit: int) -> subprocess.CompletedProcess[str]:
        words = shlex.split(argv[-1].split(" exec ")[1].split(";")[0])
        seen.append(words[words.index("--host-name") + 1])
        read = ModelHostUnitsRead(
            contract_digest=host_units.contract_digest(TEXT),
            rows=tuple(ModelHostUnitRow(unit=u, state="in_sync") for u in UNITS),
        )
        return subprocess.CompletedProcess(argv, 0, read.model_dump_json(), "")

    targets, _, _ = host_unit_targets(POLICY, {"ONEX_LAB_RUN_HOSTS": str(path)})
    host_units.HostUnitsSweep(
        text=TEXT,
        root=tmp_path,
        run=run,
        local_command=[sys.executable],
        local_names=[],
        roots=["/srv/registry"],
    ).sweep(targets, repair=False)

    assert seen == ["h1", "h2"]


class _Store(InMemoryOverlayStore):
    def __init__(
        self, document: dict[str, object] | None, *, broken: bool = False
    ) -> None:
        super().__init__()
        self.document, self.broken = document, broken

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        if self.broken:
            raise ConnectionError("down")
        return None if self.document is None else {"document": self.document}


def test_unit_change_installs_reach_is_the_stored_record_and_unread_is_named() -> None:
    assert host_units.read_reach({}, store=_Store({"install_hosts": ["h1"]})) == (
        frozenset({"h1"}),
        "",
    )
    reach, note = host_units.read_reach({}, store=_Store(None, broken=True))

    assert reach == frozenset()
    assert note.startswith("reach record unread: settings record host_units_reach")


@pytest.mark.parametrize(
    ("append", "code"),
    [("true", 0), ("false", 3), ("", 3)],
    ids=["delivered", "refused", "no-command"],
)
def test_unit_change_installs_from_their_own_tick_and_an_undelivered_report_fails_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, append: str, code: int
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    table = tmp_path / "hosts.yaml"
    name = socket.gethostname()
    table.write_text(
        yaml.safe_dump(
            {"hosts": [{"name": name, "target": name, "roles": ["desired-publisher"]}]}
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ONEX_LAB_RUN_HOSTS", str(table))
    monkeypatch.setattr(host_units, "read_reach", lambda *_a, **_k: (frozenset(), ""))

    def one_stale(argv: Sequence[str], limit: int) -> subprocess.CompletedProcess[str]:
        read = ModelHostUnitsRead(
            contract_digest=host_units.contract_digest(TEXT),
            rows=tuple(
                ModelHostUnitRow(unit=u, state="differs" if u == C15 else "in_sync")
                for u in UNITS
            ),
        )
        return subprocess.CompletedProcess(argv, 0, read.model_dump_json(), "")

    monkeypatch.setattr(host_units, "run_bounded", one_stale)
    state = tmp_path / "state"

    done = host_units_tick.main(
        [
            "--omni-home",
            str(root),
            "--state-dir",
            str(state),
            "--ledger-append-command",
            append,
        ]
    )

    last = json.loads((state / "last-run.json").read_text(encoding="utf-8"))
    assert (done, last["exit_code"]) == (code, code), last["diagnostics"]
    assert any(line.startswith(f"unit sweep {name}:") for line in last["diagnostics"])


def test_unit_change_installs_read_the_host_table_before_the_old_unit_file(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = ModelRegistryUnitsRequest(
        unit=C15,
        mode="dry-run",
        home=str(lab.home),
        registry_root=str(lab.root),
        host_name="old-host",
        ledger_host_name="old-ledger-host",
        ledger_path=str(lab.root / "old-ledger.md"),
        workspace_config_root=str(lab.root / "config"),
    )
    monkeypatch.setattr(host_units.trees, "rerender_request", lambda *_a: old)
    row = {
        **lab.row.model_dump(mode="json"),
        "ledger_path": "$OMNI_HOME/declared-ledger.md",
    }

    request, differing = host_units.declared_rerender(
        lab.root,
        C15,
        lab.home,
        UNITS,
        host_units.declared_inputs(row, HOST, lab.root),
    )

    assert request.host_name == HOST
    assert request.ledger_host_name == HOST
    assert request.ledger_path == str(lab.root / "declared-ledger.md")
    assert {"host_name", "ledger_host_name", "ledger_path"} <= set(differing)


def test_unit_change_installs_alarm_the_same_failure_again_after_a_clean_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    table = tmp_path / "hosts.yaml"
    name = socket.gethostname()
    table.write_text(
        yaml.safe_dump(
            {"hosts": [{"name": name, "target": name, "roles": ["desired-publisher"]}]}
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ONEX_LAB_RUN_HOSTS", str(table))
    monkeypatch.setattr(
        host_units, "read_reach", lambda *_a, **_k: (frozenset({name}), "")
    )
    stale = [True]

    def host_answers(
        argv: Sequence[str], limit: int
    ) -> subprocess.CompletedProcess[str]:
        if "install" in argv:
            return subprocess.CompletedProcess(argv, 1, "", "boom")
        rows = tuple(
            ModelHostUnitRow(unit=u, state="differs", installable=True)
            if u == C15 and stale[0]
            else ModelHostUnitRow(unit=u, state="in_sync")
            for u in UNITS
        )
        read = ModelHostUnitsRead(
            contract_digest=host_units.contract_digest(TEXT), rows=rows
        )
        return subprocess.CompletedProcess(argv, 0, read.model_dump_json(), "")

    monkeypatch.setattr(host_units, "run_bounded", host_answers)
    sent: list[str] = []
    monkeypatch.setattr(
        host_units, "append_friction", lambda **kwargs: sent.append(kwargs["row"])
    )
    command = [
        "--omni-home",
        str(root),
        "--state-dir",
        str(tmp_path / "state"),
        "--ledger-append-command",
        "true",
    ]

    for is_stale in (True, False, True):
        stale[0] = is_stale
        host_units_tick.main(command)

    alarms = [row for row in sent if f"| unit={C15} |" in row]
    assert len(alarms) == 2, f"planted kept-memory: {len(alarms)} alarms"
