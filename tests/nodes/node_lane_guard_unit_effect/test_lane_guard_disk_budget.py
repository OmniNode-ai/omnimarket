# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A guarded lane is held to the size the settings store allows its own folders (OMN-28680).

On 2026-12-28 one running lane's own folder grew from 32.3 GiB to 73.4 GiB in eleven minutes, while the guard that started
it bounded its time, memory, processor and process count and nothing on disk. The planted lanes here run under the real
guard program and hold real files; a GiB is read as a MiB so that a test can write past the limit.
"""

import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.handlers.overlay_store.snapshot_root import FileOverlaySnapshot
from omnimarket.models.lane_closeout.model_lane_guard_end_record import (
    EnumLaneGuardEndCause,
    ModelLaneGuardEndRecord,
)
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from omnimarket.nodes.node_lane_guard_unit_effect import (
    runtime_lane_guard_host as host,
)
from omnimarket.nodes.node_lane_guard_unit_effect.handlers.handler_lane_disk_budget import (
    HandlerLaneDiskBudget,
    HostLaneDiskBudgetPorts,
    build_container,
    held_bytes,
    run,
)
from omnimarket.nodes.node_lane_guard_unit_effect.models.model_lane_disk_budget import (
    EnumLaneDiskBudgetState,
    ModelLaneDiskBudgetRequest,
    ModelLaneDiskBudgetResult,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import ModelAppendOutcome
from tests.nodes.lane_closeout_support import (
    GIT_ENV,
    add_worktree,
    clone,
    commit,
    git,
    make_origin,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

MIB = 1024**2
State = EnumLaneDiskBudgetState
LIMIT = {"limit_gib": 5, "warn_percent": 80}


class _Lab(HostLaneDiskBudgetPorts):
    """One host in a temporary folder: a runs folder, the settings, and lanes under the real guard program."""

    rows: list[str]

    def __init__(self, root: Path) -> None:
        super().__init__({"ONEX_HOST_NAME": "big"})
        self.root, self.rows, self.refuses = root, [], False
        self.runs = root / "runs"
        self.guards: dict[str, subprocess.Popen[bytes]] = {}
        # A unit is one name on the whole host, and tests run beside each other.
        self.tail = uuid4().hex[:6]
        self.runs.mkdir()
        self.settings({"big": {**LIMIT, "runs_dirs": ["/elsewhere", str(self.runs)]}})

    @property
    def store(self) -> FileOverlaySnapshot:
        """The host's kept copy of the settings store, where the contract declares it under the home folder."""
        return FileOverlaySnapshot(self.root / ".local/state/onex/overlay-store")

    def settings(self, hosts: object) -> None:
        """The host's kept copy of the settings store's record, as the store reader writes it."""
        now, document = datetime.now(UTC), {"hosts": hosts}
        self.store.write(
            ModelOverlayStoreRecord(
                overlay_id="lane_disk_limits",
                digest=document_digest(document),
                document=document,
                source_ref="lane_disk_limits@test",
                loaded_by="test",
                loaded_at=now,
            ),
            written_at=now,
        )

    def start(self, lane: str, mib: int, folder: Path | None = None) -> str:
        """A lane that holds ``mib`` MiB in ``folder`` (its run folder when none is given) and then waits."""
        unit = f"{host.UNIT_PREFIX}{lane}-{self.tail}"
        run = self.runs / f"run-{lane}"
        run.mkdir(exist_ok=True)
        target = folder or run
        target.mkdir(parents=True, exist_ok=True)
        (target / "part").write_bytes(os.urandom(mib * MIB))
        self.guards[unit] = subprocess.Popen(
            [
                *(sys.executable, host.__file__, "run", "--unit", unit),
                *("--lane", lane, "--runtime-s", "120", "--mem-bytes", str(64 * MIB)),
                *("--stop-notice-s", "1", "--record-dir", str(self.root / "records")),
                *("--worktrees-dir", str(self.root / "omni_worktrees")),
                *("--git-timeout-s", "20", "--max-trees", "20", "--"),
                *(sys.executable, "-c", "import time; time.sleep(100)"),
            ],
            cwd=run,
            stderr=subprocess.DEVNULL,
        )
        until = time.monotonic() + 30
        while not any(p.tag == unit for p in self.processes()):
            assert time.monotonic() < until, f"{unit} did not start"
            time.sleep(0.1)
        return unit

    def processes(self) -> list[host.Proc]:
        """The real process table, without the lanes this test did not start and the guards that have ended.

        macOS hides the environment, and with it the unit's tag, from ps: there a guard's child is tagged by its parent.
        """
        mine = {g.pid: unit for unit, g in self.guards.items() if g.poll() is None}
        table = host.read_proc_table()
        for p in table:
            if not sys.platform.startswith("linux") and p.ppid in mine:
                p.tag = mine[p.ppid]
        return [p for p in table if p.tag in self.guards or p.pid in mine]

    def folder_of(self, pid: int) -> str:
        if sys.platform.startswith("linux"):
            return super().folder_of(pid)
        tag = next(p.tag for p in self.processes() if p.pid == pid)
        return str(self.runs / f"run-{str(tag)[len(host.UNIT_PREFIX) : -7]}")

    def append(self, row: str) -> ModelAppendOutcome:
        """The work record in memory; it refuses while ``refuses`` is set."""
        if self.refuses:
            return ModelAppendOutcome(status="refused", message="no")
        self.rows.append(row)
        return ModelAppendOutcome(status="accepted")

    def check(self, name: str = "big", dry_run: bool = False) -> Any:
        handler = build_container(self).get_service(HandlerLaneDiskBudget)
        result: ModelLaneDiskBudgetResult = handler.handle(
            ModelLaneDiskBudgetRequest(
                host_name=name, state_dir=str(self.root / "state"), dry_run=dry_run
            )
        )
        return result

    def runs_on(self, unit: str) -> bool:
        return self.guards[unit].poll() is None

    def record(self, unit: str) -> ModelLaneGuardEndRecord:
        return ModelLaneGuardEndRecord.model_validate_json(
            (self.root / "records" / f"{unit}.json").read_text()
        )


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Lab]:
    monkeypatch.setattr(host, "GIB", MIB)
    monkeypatch.setenv("HOME", str(tmp_path.resolve()))
    for key, value in GIT_ENV.items():
        monkeypatch.setenv(key, value)
    held = _Lab(tmp_path.resolve())
    yield held
    for unit, guard in held.guards.items():
        if guard.poll() is None:
            guard.terminate()
            guard.wait(timeout=60)
        host.reap_unit(unit)


def test_budget_stop_ends_the_lane_past_the_limit_and_leaves_the_one_beside_it(
    lab: _Lab,
) -> None:
    grower, small = lab.start("grower", 6), lab.start("small", 1)
    result = lab.check()
    readings = {r.unit: r for r in result.readings}
    assert result.errors == ()
    assert readings[grower].state is State.STOPPED
    assert readings[grower].record_named
    assert readings[grower].largest.endswith("run-grower/part")
    assert readings[small].state is State.UNDER
    assert (lab.runs_on(grower), lab.runs_on(small)) == (False, True)
    record = lab.record(grower)
    assert record.cause is EnumLaneGuardEndCause.DISK_BUDGET
    assert record.disk_limit_bytes == 5 * MIB
    assert record.disk_held_bytes is not None
    assert record.disk_held_bytes >= 6 * MIB
    (row,) = lab.rows
    assert " | STATUS | " in row
    assert " | decision=stopped | cause=disk_budget | host=big | about=grower" in row
    assert "held 6.0 of 5 GiB" in row


def test_budget_stop_reads_only_in_a_dry_run(lab: _Lab) -> None:
    grower = lab.start("grower", 6)
    (reading,) = lab.check(dry_run=True).readings
    assert reading.held_bytes >= 6 * MIB
    assert lab.runs_on(grower)
    assert lab.rows == []


def test_warned_lane_is_told_once_and_runs_on(lab: _Lab) -> None:
    near = lab.start("near", 4)
    lab.refuses = True
    assert "row not written: refused no" in lab.check().errors[0]
    lab.refuses = False
    for _ in range(2):  # the refused message is sent again, the accepted one is not
        (reading,) = lab.check().readings
        assert reading.state is State.WARNED
    (row,) = lab.rows
    stamp = row.split(" | ")[0]
    assert f"{stamp} | MSG | from=lane-disk-budget | to=near | " in row
    assert f" | id={stamp}-lane-disk-budget | " in row
    assert "hold 4.0 of 5 GiB" in row
    assert lab.runs_on(near)


def test_budget_stop_keeps_work_that_is_on_no_remote(lab: _Lab) -> None:
    canon = clone(lab.root, make_origin(lab.root), lab.root / "canon")
    tree = add_worktree(
        canon, lab.root / "omni_worktrees" / "grower" / "repo", "lane-grower"
    )
    commit(tree)
    head = git(tree, "rev-parse", "HEAD")
    unit = lab.start("grower", 6, folder=tree)
    (reading,) = lab.check().readings
    assert reading.state is State.STOPPED
    assert git(tree, "rev-parse", "HEAD") == head
    assert (tree / "part").stat().st_size == 6 * MIB
    (seen,) = lab.record(unit).trees
    assert (seen.unpushed_commits, seen.changed_files) == (1, 1)


def test_size_read_counts_only_what_the_lane_alone_holds(tmp_path: Path) -> None:
    store, own, nested = tmp_path / "store", tmp_path / "own", tmp_path / "own" / "ctx"
    for folder in (store, nested, own / "env", own / "copy"):
        folder.mkdir(parents=True)
    (store / "package").write_bytes(b"p" * MIB)
    os.link(store / "package", own / "env" / "package")
    (own / "env" / "own-part").write_bytes(b"o" * MIB)
    os.link(own / "env" / "own-part", own / "copy" / "own-part")
    (nested / "log").write_bytes(b"l" * MIB)
    # A link with a long target holds a block of its own on ext4; this one is short, so only following it would count.
    (own / "away").symlink_to("../store")
    one = (own / "env" / "own-part").stat().st_blocks * 512
    held = held_bytes([str(own), str(nested), str(tmp_path / "missing")])
    assert sum(held.values()) == 2 * one
    assert held[os.path.realpath(nested)] == one


def test_size_read_of_a_lane_outside_the_runs_folder_stops_nothing(lab: _Lab) -> None:
    unit = lab.start("grower", 6)
    lab.settings({"big": {**LIMIT, "runs_dirs": [str(lab.root / "elsewhere")]}})
    (reading,) = lab.check().readings
    assert reading.state is State.UNREAD
    assert "no run folder" in reading.why
    assert lab.runs_on(unit)


def test_stored_limit_absent_is_said_and_stops_nothing(lab: _Lab) -> None:
    unit = lab.start("grower", 6)
    other = lab.check("other")
    assert (other.limited, other.why) == (
        False,
        "the settings store holds no size limit for the host",
    )
    lab.store.path_of("lane_disk_limits").unlink()
    assert "holds no size limits" in lab.check().why
    assert lab.runs_on(unit)


@pytest.mark.parametrize("bad", [{"limit_gib": 0}, {"warn_percent": 100}, {"gb": 1}])
def test_stored_limit_that_is_unusable_ends_the_pass_by_name(
    lab: _Lab,
    bad: dict[str, int],
    capsys: pytest.CaptureFixture[str],
) -> None:
    lab.settings({"big": {**LIMIT, "runs_dirs": [str(lab.runs)], **bad}})
    code = run(["--state-dir", str(lab.root / "state")], {"ONEX_HOST_NAME": "big"})
    assert code == 3
    line = json.loads(capsys.readouterr().out)
    assert line["status"] == "settings_unusable"
    assert "lane_disk_limits" in line["detail"]
    beat = json.loads((lab.root / "state" / "last-run.json").read_text())
    assert (beat["exit_code"], beat["result"]) == (3, line)


async def test_stored_limit_is_set_in_the_store_and_a_bad_row_writes_nothing() -> None:
    def request(value: object) -> ModelOverlaySettingSetRequest:
        return ModelOverlaySettingSetRequest.model_validate(
            {
                "overlay_id": "lane_disk_limits",
                "key": "hosts",
                "value": value,
                "actor": ACTOR,
            }
        )

    row = {**LIMIT, "runs_dirs": ["/runs"]}
    handler, bus, _ = build(live={})
    result = await handler.handle(request({"big": row}))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert record["document"] == {"hosts": {"big": row}}
    for bad in ({**row, "limit_gib": 0}, LIMIT, {**row, "limit_gb": 1}):
        handler, bus, _ = build(live={})
        with pytest.raises(SettingValueInvalidError):
            await handler.handle(request({"big": bad}))
        assert bus.published == []


def test_stored_limit_is_read_each_minute_by_a_host_unit(
    capsys: pytest.CaptureFixture[str],
) -> None:
    unit = load_units()["lane-disk-budget-systemd"]
    assert unit["module"] == HandlerLaneDiskBudget.__module__.rsplit(".", 2)[0]
    assert unit["environment_inputs"] == {"ONEX_HOST_NAME": "ledger_host_name"}
    assert "ONEX_LEDGER_BUS_APPEND_COMMAND" in unit["environment"]
    assert (unit["platform"], unit["schedule"]["start_interval"]) == ("systemd", 60)
    assert unit["schedule"]["run_timeout_s"] > host.STOP_NOTICE_S + host.KILL_AFTER_S
    assert run(unit["probe_argv"], {}) == 0
    assert json.loads(capsys.readouterr().out) == {"status": "probe_ok"}
