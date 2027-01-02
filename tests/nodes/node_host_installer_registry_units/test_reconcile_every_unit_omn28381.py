# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host reconcile compares every registry unit on every lab host (OMN-28581).

Hosts, the installer and ssh are fakes: nothing here installs or restarts anything.
"""

from __future__ import annotations

import json
import shlex
import socket
import subprocess
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import pytest
import yaml

from omnimarket.handlers.ledger_row_grammar import (
    GOVERNED_LEDGER_NAMES,
    row_refusals,
)
from omnimarket.models.host_installer_registry_units import (
    ModelRegistryUnitsRequest,
    ModelRegistryUnitsResult,
)
from omnimarket.models.model_host_units_sweep import (
    HostUnitState,
    ModelHostUnitRow,
    ModelHostUnitsRead,
    ModelHostUnitsReport,
    ModelHostUnitsTarget,
)
from omnimarket.nodes.node_host_reconcile_compute.handlers.handler_host_reconcile_compute import (
    HandlerHostReconcileCompute,
)
from omnimarket.nodes.node_host_reconcile_effect import runtime_host_units
from omnimarket.nodes.node_host_reconcile_effect.handlers import (
    handler_host_reconcile_effect as host_units,
)
from omnimarket.nodes.node_host_reconcile_effect.handlers.adapter_schedule_cli import (
    host_unit_targets,
)
from tests.test_host_reconcile_effect import (
    RecordingEvaluator,
    RecordingPublisher,
    command,
    handler,
    setup_workspace,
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


def sweep(fake: host_units.Runner, tmp_path: Path) -> host_units.HostUnitsSweep:
    return host_units.HostUnitsSweep(
        text=CONTRACT,
        root=tmp_path,
        run=fake,
        local_command=["python"],
        local_names=["driver"],
        roots=["/srv/registry"],
        reach=["h1", "h2"],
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

    assert " | MSG | from=onex-host-reconcile-h1 | to=orchestrator |" in row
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


# The reconcile itself: the sweep's caller, run with the real units contract.

REAL_POLICY, REAL_UNITS = host_units.load_policy(host_units.contract_text())
REAL_UNIT = next(
    name
    for name, spec in REAL_UNITS.items()
    if spec.get("kind") in REAL_POLICY.installable_kinds
    and name not in REAL_POLICY.protected
)


class Recorded:
    """Every lab host answers that REAL_UNIT is stale and every other unit is equal."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(
        self, argv: Sequence[str], limit: int
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        if self.installs_in([list(argv)]):
            return subprocess.CompletedProcess(argv, 0, "{}", "")
        read = ModelHostUnitsRead(
            contract_digest=host_units.contract_digest(host_units.contract_text()),
            rows=tuple(
                ModelHostUnitRow(
                    unit=unit,
                    state="differs" if unit == REAL_UNIT else "in_sync",
                    installable=unit == REAL_UNIT,
                )
                for unit in REAL_UNITS
            ),
        )
        return subprocess.CompletedProcess(argv, 0, read.model_dump_json(), "")

    @staticmethod
    def installs_in(calls: list[list[str]]) -> list[list[str]]:
        return [c for c in calls if f"install {REAL_UNIT}" in " ".join(c)]


def reconcile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: Literal["check", "repair"] = "repair",
    *,
    append: str | None = None,
    sweeper: str = "",
    ledger_name: str = "",
    holder: str = "",
) -> tuple[Recorded, list[str], list[str]]:
    """Run the reconcile; return the host calls, the MSG rows written and the diagnostics."""
    root = setup_workspace(tmp_path, monkeypatch)
    me = sweeper or socket.gethostname()
    mine: dict[str, object] = {"name": me, "roles": ["desired-publisher"]}
    other: dict[str, object] = {"name": "h1"}
    if holder:  # ``holder`` has the sweeping role; this host is only listed
        mine, other = {"name": me}, {"name": holder, "roles": ["desired-publisher"]}
    for key, value in table(tmp_path, mine, other).items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("ONEX_LEDGER_HOST_NAME", ledger_name)
    fake = Recorded()
    monkeypatch.setattr(host_units, "run_bounded", fake)
    monkeypatch.setattr(
        host_units, "read_reach", lambda *_a, **_k: (frozenset({"h1", me}), "")
    )
    out = tmp_path / "rows"
    writer = tmp_path / "append.py"
    writer.write_text(
        "import sys\nopen(sys.argv[1], 'a').write(sys.stdin.read())\n",
        encoding="utf-8",
    )
    if append is None:
        append = shlex.join([sys.executable, str(writer), str(out)])
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, mode, ledger_append_command=append)
    )
    rows = out.read_text(encoding="utf-8").splitlines() if out.exists() else []
    msgs = [r for r in rows if "from=onex-host-reconcile" in r]
    return fake, msgs, list(result.diagnostics)


def test_a_repair_reconcile_sweeps_installs_and_writes_one_msg_per_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, msgs, said = reconcile(tmp_path, monkeypatch)

    count = len(REAL_UNITS)
    assert len(fake.installs_in(fake.calls)) == 2
    assert len(msgs) == 2
    assert all(f"units_declared={count} | units_compared={count}" in m for m in msgs)
    assert all(f"differs={REAL_UNIT} | installed={REAL_UNIT}" in m for m in msgs)
    assert all(f"to={REAL_POLICY.report_to} |" in m for m in msgs)
    assert (
        f"unit sweep h1: compared={count}/{count} differs=1 installed=1 unread=0"
        in (said)
    )
    local = next(c for c in fake.calls if c[0] == sys.executable)
    assert local[1:4] == [
        "-m",
        "omnimarket.nodes.node_host_reconcile_effect.runtime_host_units",
        "read",
    ]


def test_a_check_reconcile_installs_nothing_and_writes_no_msg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, msgs, said = reconcile(tmp_path, monkeypatch, "check")

    assert len(fake.calls) == 2
    assert fake.installs_in(fake.calls) == []
    assert msgs == []
    assert any(line.startswith("unit sweep h1:") for line in said)


def test_a_reconcile_on_a_host_that_is_not_the_sweeper_reads_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, msgs, _ = reconcile(tmp_path, monkeypatch, sweeper="another-host")

    assert fake.calls == []
    assert msgs == []


def test_a_listed_lab_host_without_the_sweeping_role_reads_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, msgs, _ = reconcile(tmp_path, monkeypatch, holder="h1")

    assert fake.calls == []
    assert msgs == []


SCRATCH_APPENDER = """
import sys
from pathlib import Path

from omnimarket.handlers.ledger_row_grammar import (
    refusal_for_payload,
    refusal_for_state,
)

ledger, rows = Path(sys.argv[1]), sys.stdin.read()
refusal = refusal_for_payload(rows, ledger.name) or refusal_for_state(
    rows, ledger.read_text(), ledger.name
)
if refusal:
    sys.exit(refusal)
with ledger.open("a") as out:
    out.write(rows)
"""


def test_the_ledger_grammar_accepts_the_msg_of_every_swept_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = tmp_path / sorted(GOVERNED_LEDGER_NAMES)[0]
    ledger.write_text("", encoding="utf-8")
    appender = tmp_path / "scratch_append.py"
    appender.write_text(SCRATCH_APPENDER, encoding="utf-8")
    command_line = shlex.join([sys.executable, str(appender), str(ledger)])

    _, _, said = reconcile(tmp_path, monkeypatch, append=command_line)

    assert not [line for line in said if "not written" in line]
    rows = ledger.read_text(encoding="utf-8").splitlines()
    assert len(rows) == 2
    assert all(f"| to={REAL_POLICY.report_to} |" in row for row in rows)


@pytest.mark.parametrize("name", ["h1", "user@h2", "row name"])
def test_the_msg_of_any_host_name_follows_the_grammar(name: str) -> None:
    report = ModelHostUnitsReport(host=name, declared=1, compared=0, unread=("a",))

    row = host_units.message_row(
        report, to="orchestrator", at=datetime(2026, 1, 1, tzinfo=UTC)
    )

    assert row_refusals(row) == []


def test_the_ledger_host_name_also_names_the_sweeping_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, msgs, _ = reconcile(
        tmp_path, monkeypatch, sweeper="row-name", ledger_name="row-name"
    )

    assert len(msgs) == 2
    assert any(c[0] == sys.executable for c in fake.calls)


@pytest.mark.parametrize("append", ["", "false"])
def test_a_msg_that_is_not_written_is_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, append: str
) -> None:
    _, _, said = reconcile(tmp_path, monkeypatch, append=append)

    assert any("unit sweep MSG for h1 not written" in line for line in said)


def test_a_sweep_that_cannot_run_is_said_and_keeps_the_verdict_lines_last(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    monkeypatch.setenv("ONEX_LAB_RUN_HOSTS", str(tmp_path / "absent.yaml"))
    evaluator = RecordingEvaluator()

    result = handler(evaluator, RecordingPublisher()).handle(command(root, "check"))

    assert any("unit sweep not run" in line for line in result.diagnostics)
    verdict = HandlerHostReconcileCompute().handle(evaluator.requests[-1]).verdict_lines
    assert result.diagnostics[-len(verdict) :] == verdict


# The local read: every reason a stale unit is held back, and every answer of the installer.


def one_unit(tmp_path: Path, **spec: object) -> tuple[str, Path, Path]:
    contract = yaml.safe_load(CONTRACT)
    contract["units"] = {"u": {"platform": "systemd", "label": "onex-u", **spec}}
    home, root = tmp_path / "home", tmp_path / "root"
    (home / ".config/systemd/user").mkdir(parents=True)
    (home / ".config/systemd/user/onex-u.timer").write_text("", encoding="utf-8")
    return yaml.safe_dump(contract), home, root


def put_record(root: Path, body: str) -> None:
    record = root / ".onex_state/u/u.installed.json"
    record.parent.mkdir(parents=True)
    record.write_text(body, encoding="utf-8")


def answered(stdout: str, stderr: str = "") -> host_units.Installer:
    def installer(request: ModelRegistryUnitsRequest) -> ModelRegistryUnitsResult:
        return ModelRegistryUnitsResult(
            unit=request.unit,
            mode=request.mode,
            status="failure",
            exit_code=1,
            stdout=stdout,
            stderr=stderr,
        )

    return installer


CANONICAL = json.dumps({"project_is_canonical": True})
TICKING = "registry_module_tick"


@pytest.mark.parametrize(
    ("kind", "record", "why"),
    [
        (TICKING, CANONICAL, ""),
        ("other", CANONICAL, "kind other is not installed by the reconcile"),
        (TICKING, None, "no install record"),
        (
            TICKING,
            json.dumps({"held": True, "project_is_canonical": True}),
            "held by an operator",
        ),
        (TICKING, "{}", "installed from another tree (the pinned tree pass owns it)"),
        (TICKING, "[1]", "unreadable install record"),
    ],
)
def test_why_a_stale_unit_is_held_back(
    tmp_path: Path, kind: str, record: str | None, why: str
) -> None:
    text, home, root = one_unit(tmp_path, kind=kind, module=TICK)
    if record is not None:
        put_record(root, record)

    [row] = host_units.read_units(
        root,
        home,
        text,
        answered("UNIT DIFFERS FROM RENDER u\n"),
        lambda spec: spec,
        "linux",
    ).rows

    assert (row.state, row.detail, row.installable) == ("differs", why, not why)


@pytest.mark.parametrize(
    ("stdout", "stderr", "state", "detail"),
    [
        ("RETIRED DROP-IN PRESENT x\n", "", "differs", "no install record"),
        ("DROP-IN SYNCS AN ENVIRONMENT x\n", "", "differs", "no install record"),
        ("UNIT TEXT IN SYNC\n", "", "in_sync", ""),
        (
            "UNIT TEXT IN SYNC\nUNIT TEXT NOT COMPARED x\n",
            "",
            "unread",
            "UNIT TEXT NOT COMPARED x",
        ),
        ("", "broke", "unread", "broke"),
        (
            "",
            "",
            "unread",
            "the installer's status compares no text for this unit",
        ),
    ],
)
def test_what_the_installer_status_says_about_a_unit(
    tmp_path: Path, stdout: str, stderr: str, state: str, detail: str
) -> None:
    text, home, root = one_unit(tmp_path, kind=TICKING, module=TICK)

    [row] = host_units.read_units(
        root, home, text, answered(stdout, stderr), lambda spec: spec, "linux"
    ).rows

    assert (row.state, row.detail) == (state, detail)


def test_an_installer_that_cannot_run_is_unread(tmp_path: Path) -> None:
    text, home, root = one_unit(tmp_path, kind=TICKING, module=TICK)

    def installer(request: ModelRegistryUnitsRequest) -> ModelRegistryUnitsResult:
        raise OSError("no installer")

    [row] = host_units.read_units(
        root, home, text, installer, lambda spec: spec, "linux"
    ).rows

    assert (row.state, row.detail) == ("unread", "no installer")


@pytest.mark.parametrize(
    ("platform", "host_platform", "view", "state"),
    [
        ("launchd", "linux", {}, "not_applicable"),
        ("systemd", "darwin", {}, "not_applicable"),
        ("any", "darwin", {}, "in_sync"),
        ("systemd", "darwin", {"platform": "launchd"}, "in_sync"),
    ],
)
def test_a_unit_is_compared_on_the_platform_of_its_host_view(
    tmp_path: Path,
    platform: str,
    host_platform: str,
    view: dict[str, str],
    state: str,
) -> None:
    text, home, root = one_unit(tmp_path, kind=TICKING, module=TICK, platform=platform)

    [row] = host_units.read_units(
        root,
        home,
        text,
        answered("UNIT TEXT IN SYNC\n"),
        lambda spec: {**spec, **view},
        host_platform,
    ).rows

    assert row.state == state


@pytest.mark.parametrize(
    "installed",
    [".config/systemd/user/u.service", "Library/LaunchAgents/u.plist"],
)
def test_a_unit_with_no_label_is_found_by_its_name(
    tmp_path: Path, installed: str
) -> None:
    text, home, root = one_unit(tmp_path, kind=TICKING, module=TICK, label="")
    (home / installed).parent.mkdir(parents=True, exist_ok=True)
    (home / installed).write_text("", encoding="utf-8")

    [row] = host_units.read_units(
        root, home, text, answered("UNIT TEXT IN SYNC\n"), lambda spec: spec, "linux"
    ).rows

    assert row.state == "in_sync"


def test_an_allowed_unit_reaches_the_installer_and_an_unknown_one_does_not(
    tmp_path: Path,
) -> None:
    text, home, root = one_unit(tmp_path, kind=TICKING, module=TICK)
    put_record(root, CANONICAL)
    seen: list[tuple[str, str]] = []

    def installer(request: ModelRegistryUnitsRequest) -> ModelRegistryUnitsResult:
        seen.append((request.unit, request.mode))
        return ModelRegistryUnitsResult(
            unit=request.unit, mode=request.mode, status="success", exit_code=0
        )

    assert host_units.install_unit(root, home, "u", text, installer).exit_code == 0
    unknown = host_units.install_unit(root, home, "nobody", text, installer)

    assert seen == [("u", "install")]
    assert unknown.exit_code == 2
    assert "not a unit of the registry units contract" in unknown.stderr


def test_the_host_side_verbs_print_one_json_line_and_exit_as_the_installer_did(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(host_units, "contract_text", lambda: CONTRACT)
    root = ["--omni-home", str(tmp_path)]

    assert runtime_host_units.main(["read", *root]) == 0
    read = ModelHostUnitsRead.model_validate_json(capsys.readouterr().out)
    assert [r.unit for r in read.rows] == ["stale", "equal", "rollout"]
    assert runtime_host_units.main(["install", "rollout", *root]) == 2
    assert "carries other work" in capsys.readouterr().out
    # The read compares each unit as this host's platform view declares it.
    monkeypatch.setattr(
        runtime_host_units,
        "for_host_platform",
        lambda spec: {**spec, "platform": "other"},
    )
    assert runtime_host_units.main(["read", *root]) == 0
    viewed = ModelHostUnitsRead.model_validate_json(capsys.readouterr().out)
    assert {r.state for r in viewed.rows} == {"not_applicable"}


# The sweeping side: routes, unread answers, failed installs and the message.


@pytest.mark.parametrize(
    ("names", "expected"),
    [(["h1"], True), (["h1.lan"], True), (["", "h2"], False)],
)
def test_a_host_knows_itself_by_its_full_or_short_name(
    names: list[str], expected: bool
) -> None:
    assert host_units.is_this_host(host("h1"), names) is expected


def test_the_remote_line_runs_in_the_first_registry_root_that_exists() -> None:
    policy, _ = host_units.load_policy(CONTRACT)

    line = host_units.remote_script(["~/reg", "/srv/reg"], policy, ["install", "u"])

    assert line.startswith('PATH="$HOME/bin:$PATH"; for d in "$HOME/reg" "/srv/reg";')
    assert (
        'cd "$d/omnimarket" && exec uv run --frozen --no-sync python -m '
        "omnimarket.nodes.node_host_reconcile_effect.runtime_host_units "
        'install u --omni-home "$d"' in line
    )
    assert line.endswith("exit 66")


@pytest.mark.parametrize(("first", "tried"), [(255, ["a", "b"]), (1, ["a"])])
def test_the_next_route_is_tried_only_when_ssh_itself_fails(
    tmp_path: Path, first: int, tried: list[str]
) -> None:
    seen: list[str] = []

    def run(argv: Sequence[str], limit: int) -> subprocess.CompletedProcess[str]:
        seen.append(argv[-2])
        code = first if argv[-2] == "a" else 255
        return subprocess.CompletedProcess(argv, code, "", "no")

    target = ModelHostUnitsTarget(
        name="h", names=("h",), routes=(("ssh", "a"), ("ssh", "b"))
    )
    one = host_units.HostUnitsSweep(
        text=CONTRACT,
        root=tmp_path,
        run=run,
        local_command=[],
        local_names=[],
        roots=[],
    )

    [report] = one.sweep([target], repair=True)

    assert seen == tried
    assert report.compared == 0


@pytest.mark.parametrize(
    ("outcome", "reason"),
    [
        ((0, ""), "read exited 0"),
        ((1, "{}"), "read exited 1"),
        ((0, "not json"), "ValidationError"),
        (OSError("gone"), "OSError: gone"),
        (subprocess.TimeoutExpired("ssh", 1), "TimeoutExpired"),
    ],
)
def test_a_read_that_answers_nothing_usable_is_unread(
    tmp_path: Path, outcome: tuple[int, str] | Exception, reason: str
) -> None:
    def run(argv: Sequence[str], limit: int) -> subprocess.CompletedProcess[str]:
        if isinstance(outcome, Exception):
            raise outcome
        code, out = outcome
        return subprocess.CompletedProcess(argv, code, out, "")

    [report] = sweep(run, tmp_path).sweep([host("h1")], repair=True)

    assert report.unread == ("stale", "equal", "rollout")
    assert report.compared == 0
    assert report.unread_reason.startswith(reason)


def test_the_last_line_is_the_answer_and_a_missing_row_is_unread(
    tmp_path: Path,
) -> None:
    body = answer(stale=("unread", False), equal=("in_sync", False)).model_dump_json()

    def run(argv: Sequence[str], limit: int) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, f"warning\n{body}\n", "")

    [report] = sweep(run, tmp_path).sweep([host("h1")], repair=True)

    assert report.unread == ("stale", "rollout")
    assert (report.declared, report.compared) == (3, 1)
    assert report.unread_reason == ""
    row = host_units.message_row(
        report, to="orchestrator", at=datetime(2026, 1, 1, tzinfo=UTC)
    )
    assert "units_declared=3 | units_compared=1 |" in row
    assert "unread=stale,rollout | unread_reason=none" in row


@pytest.mark.parametrize(("installable", "name"), [(False, "stale"), (True, "rollout")])
def test_the_host_and_the_sweeper_must_both_allow_an_install(
    tmp_path: Path, installable: bool, name: str
) -> None:
    fake = FakeHosts(h1=answer(**{name: ("differs", installable)}))

    [report] = sweep(fake, tmp_path).sweep([host("h1")], repair=True)

    assert report.reported_only == (name,)
    assert fake.installs == []


@pytest.mark.parametrize(
    "outcome", [1, OSError("gone"), subprocess.TimeoutExpired("ssh", 1)]
)
def test_an_install_that_fails_is_reported_as_failed(
    tmp_path: Path, outcome: object
) -> None:
    fake = FakeHosts(h1=answer(**STALE))

    def run(argv: Sequence[str], limit: int) -> subprocess.CompletedProcess[str]:
        if "units install" not in argv[-1]:
            return fake(argv, limit)
        if isinstance(outcome, BaseException):
            raise outcome
        return subprocess.CompletedProcess(argv, int(str(outcome)), "", "")

    [report] = sweep(run, tmp_path).sweep([host("h1")], repair=True)

    assert report.installed == ()
    assert report.install_failed == ("stale",)


def test_an_unread_reason_cannot_add_a_cell_to_the_message() -> None:
    report = ModelHostUnitsReport(
        host="h1", declared=1, compared=0, unread_reason="a | b\nc"
    )

    row = host_units.message_row(
        report, to="orchestrator", at=datetime(2026, 1, 1, tzinfo=UTC)
    )

    assert "unread_reason=a / b c |" in row
    assert "\n" not in row


def test_a_command_past_its_limit_is_stopped() -> None:
    with pytest.raises(subprocess.TimeoutExpired):
        host_units.run_bounded([sys.executable, "-c", "import time; time.sleep(30)"], 1)


def test_the_routes_carry_the_jump_user_key_timeout_and_fallbacks(
    tmp_path: Path,
) -> None:
    policy, _ = host_units.load_policy(CONTRACT)
    key = tmp_path / "key"
    key.write_text("", encoding="utf-8")
    environ = table(
        tmp_path,
        {
            "name": "h1",
            "ssh_user": "u",
            "proxy_jump": "j",
            "ssh_identity": str(key),
            "fallback_targets": ["h1-b"],
            "hostnames": ["h1-host"],
        },
        {"name": "h2", "ssh_identity": str(tmp_path / "nokey")},
        {"name": "vm", "tart": True},
    )

    targets, sweeper, _ = host_unit_targets(policy, environ)

    base = ("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5")
    assert [t.name for t in targets] == ["h1", "h2"]
    assert sweeper == "h1"
    assert targets[0].routes == (
        (*base, "-J", "j", "-i", str(key), "u@h1"),
        (*base, "-J", "j", "-i", str(key), "u@h1-b"),
    )
    assert targets[1].routes == ((*base, "h2"),)
    assert "h1-host" in targets[0].names


def test_the_units_contract_holds_the_declared_sweep_policy() -> None:
    assert REAL_POLICY.sweeping_role == "desired-publisher"
    assert REAL_POLICY.report_to == "orchestrator"
    assert REAL_POLICY.excluded_roles == ("launcher",)
    assert REAL_POLICY.installable_kinds == ("registry_module_tick",)
    assert REAL_POLICY.protected == {
        *REAL_POLICY.carries_other_work["ordered_steps"],
        "lab-rollout",
        "stability-rollout",
        "stability-refresh-serve-systemd",
        "host-drift-owner-dispatch-systemd",
        "lane-dispatch-systemd",
        "lab-fill-tick-systemd",
        "merged-change-runner-read-systemd",
        "work-ledger-serve-systemd",
        "temporal-server-systemd",
        "temporal-worker-systemd",
        "agent-message-relay-systemd",
        "test-selector-collect-serve-systemd",
        "host-disk-evict-serve-systemd",
        "host-gpu-watch-systemd",
        "k3s-agent-systemd",
    }
