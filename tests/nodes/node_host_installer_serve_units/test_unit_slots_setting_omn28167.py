# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lab host's ``unit_slots`` is written as a setting and applied by the serve installer to an idle serve only (OMN-28167).

The installer is run over the host table the setter wrote. A serve that holds a test unit is left running with its old
number, whether the unit has a process just then or only the mark the runner keeps while it holds it.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace

import pytest
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.lab_work.bus import LabWorkCaller, LabWorkHost
from omnimarket.models.overlay_keys import ModelLabHostsTable
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_host_installer_serve_units.handlers.handler_serve_units import (
    NODE_DIR,
    HandlerServeUnits,
    load_contract,
)
from omnimarket.nodes.node_lab_placement_compute.handlers import (
    HandlerNodeLabPlaceAdmission,
)
from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_host_capacity_advertise_effect import (
    HandlerHostCapacityAdvertiseEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_lab_place_admission_effect import (
    HandlerLabPlaceAdmissionEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_lab_work_unit_effect import (
    HandlerLabWorkUnitEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols import HostReading
from tests.nodes.node_host_installer_serve_units.test_host_serve_units import (
    SERVE_ENV,
    SERVE_UNIT,
    Host,
    _installed_and_running,
    _lines,
    _restarts,
)
from tests.nodes.node_host_installer_serve_units.test_host_serve_units_launchd import (
    MacHost,
)
from tests.nodes.node_lab_work_unit_effect import test_output_facts_runner as runner
from tests.unit.nodes.node_overlay_setting_set.support import LIVE_LOADED_AT, build
from tests.unit.nodes.node_overlay_setting_set.test_setting_set_lab_hosts_tmp_cache_roots import (
    OVERLAY_ID,
    request,
)

pytestmark = pytest.mark.unit

# The local repository the real runner fetches from.
origin = runner.origin

# The serve's process id, as ``Host`` answers ``systemctl show -p MainPID``.
SERVE_PID = "4242"


async def _written_table(host: Host, value: int) -> ModelLabHostsTable:
    """The host table after ``onex settings`` wrote ``unit_slots`` of ``pool-a``."""
    document = {
        "registry_root_candidates": ["/srv/lab/registry"],
        **host.table().model_dump(mode="json", exclude_unset=True),
    }
    record = ModelOverlayStoreRecord(
        overlay_id=OVERLAY_ID,
        digest=document_digest(document),
        document=document,
        source_ref=f"{OVERLAY_ID}@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")
    handler, bus, _ = build({OVERLAY_ID: record})
    await handler.handle(request("hosts.pool-a.unit_slots", value))
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    written = next(row for row in stored if row.get("overlay_id") == OVERLAY_ID)
    return ModelLabHostsTable.model_validate(written["document"])


def _installed_env(host: Host) -> dict[str, str]:
    return _lines((host.home / ".config/app" / SERVE_ENV).read_text())


def _mark(host: Host, pid: str) -> Path:
    mark = Path(_installed_env(host)["LAB_WORK_ROOT"]) / "held" / "unit-1"
    mark.parent.mkdir(parents=True, exist_ok=True)
    mark.write_text(pid)
    return mark


def _serve_restarts(host: Host) -> list[list[str]]:
    return [c for c in _restarts(host) if c[3] == SERVE_UNIT]


@pytest.mark.parametrize("busy_by", ["child-process", "held-mark"])
async def test_a_written_value_leaves_a_busy_serve_running_and_applies_when_idle(
    tmp_path: Path, busy_by: str
) -> None:
    host = _installed_and_running(tmp_path)
    assert _installed_env(host)["LAB_WORK_MAX_UNITS"] == "6"
    written = await _written_table(host, 7)
    mark = _mark(host, SERVE_PID) if busy_by == "held-mark" else None
    host.children = 0 if mark else 1

    held = host.handler(hosts=lambda: written).handle(host.request(mode="install"))

    assert held.status == "success", held.stderr
    assert held.reason == "serve-restart-held"
    assert f"held: {SERVE_UNIT}" in held.stdout
    assert _serve_restarts(host) == []
    assert _installed_env(host)["LAB_WORK_MAX_UNITS"] == "6"

    if mark:
        mark.unlink()
    host.children = 0
    host.commands.clear()
    applied = host.handler(hosts=lambda: written).handle(host.request(mode="install"))

    assert applied.status == "success", applied.stderr
    assert len(_serve_restarts(host)) == 1
    assert _installed_env(host)["LAB_WORK_MAX_UNITS"] == "7"


def test_a_mark_left_by_an_earlier_serve_process_does_not_hold(tmp_path: Path) -> None:
    host = _installed_and_running(tmp_path)
    _mark(host, "1111")
    (host.home / ".config/app" / SERVE_ENV).write_text(
        f"LAB_WORK_ROOT={host.home / 'lab-run'}\n"
    )

    result = host.handler().handle(host.request(mode="install"))

    assert result.reason == ""
    assert len(_serve_restarts(host)) == 1


def test_a_held_mark_under_the_old_work_root_holds_a_moved_serve(
    tmp_path: Path,
) -> None:
    """The running serve works under the root it started with, not the one the install is about to write."""
    host = _installed_and_running(tmp_path)
    old_root = tmp_path / "old-work"
    (host.home / ".config/app" / SERVE_ENV).write_text(f"LAB_WORK_ROOT={old_root}\n")
    _mark(host, SERVE_PID)

    result = host.handler().handle(host.request(mode="install"))

    assert result.reason == "serve-restart-held"
    assert _serve_restarts(host) == []


def test_an_unreadable_mark_counts_as_busy(tmp_path: Path) -> None:
    host = _installed_and_running(tmp_path)
    mark = _mark(host, SERVE_PID)
    mark.unlink()
    mark.mkdir()
    (host.home / ".config/app" / SERVE_ENV).write_text(
        f"LAB_WORK_ROOT={host.home / 'lab-run'}\nOLD=1\n"
    )

    result = host.handler().handle(host.request(mode="install"))

    assert result.reason == "serve-restart-held"


def test_launchd_holds_a_changed_property_list_while_a_mark_is_held(
    tmp_path: Path,
) -> None:
    host = MacHost(tmp_path)
    host.handler().handle(host.plist_request(mode="install"))
    path = next((host.home / "Library/LaunchAgents").iterdir())
    work_root = host.home / "lab-run"
    path.write_bytes(path.read_bytes().replace(b"test-lane", b"old-lane0"))
    pid = host.handler()._serve_pid(path.name.removesuffix(".plist"))
    (work_root / "held").mkdir(parents=True, exist_ok=True)
    (work_root / "held" / "unit-1").write_text(str(pid))
    host.commands.clear()

    result = host.handler().handle(host.plist_request(mode="install"))

    assert result.reason == "serve-restart-held"
    assert not host.launchctl("bootout")


@pytest.mark.parametrize("env_file_there", [True, False])
async def test_a_unit_that_arrives_after_the_first_reading_keeps_the_old_number(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env_file_there: bool
) -> None:
    host = _installed_and_running(tmp_path)
    written = await _written_table(host, 7)
    unit_file = host.home / ".config/systemd/user" / SERVE_UNIT
    unit_file.write_bytes(unit_file.read_bytes() + b"# an older unit\n")
    env_file = host.home / ".config/app" / SERVE_ENV
    if not env_file_there:
        env_file.unlink()
    before = unit_file.read_bytes(), env_file_there and env_file.read_text()
    answer = host.run
    readings: list[int] = []

    def _late(
        argv: Sequence[str], cwd: Path | None = None, unset: Sequence[str] = ()
    ) -> subprocess.CompletedProcess[str]:
        # The serve's process is read once before the files are written; the unit starts after that reading.
        if list(argv)[:1] == ["pgrep"]:
            readings.append(1)
            host.children = 0 if len(readings) == 1 else 1
        return answer(argv, cwd, unset)

    monkeypatch.setattr(host, "run", _late)

    held = host.handler(hosts=lambda: written).handle(host.request(mode="install"))

    assert held.status == "success", held.stderr
    assert held.reason == "serve-restart-held"
    assert f"held: {SERVE_UNIT}" in held.stdout
    assert _serve_restarts(host) == []
    # Both files are as they were, and systemd read them again after they were put back.
    after = unit_file.read_bytes(), env_file.is_file() and env_file.read_text()
    assert after == before
    assert host.commands.count(["systemctl", "--user", "daemon-reload"]) == 2

    monkeypatch.setattr(host, "run", answer)
    host.children = 0
    host.commands.clear()
    applied = host.handler(hosts=lambda: written).handle(host.request(mode="install"))

    assert applied.reason == ""
    assert len(_serve_restarts(host)) == 1
    assert _installed_env(host)["LAB_WORK_MAX_UNITS"] == "7"


@pytest.mark.parametrize("state", ["deactivating\n", "failed\n", ""])
async def test_a_serve_holding_a_unit_is_not_written_whatever_state_it_reports(
    tmp_path: Path, state: str
) -> None:
    host = _installed_and_running(tmp_path)
    written = await _written_table(host, 7)
    host.active = state
    _mark(host, SERVE_PID)

    held = host.handler(hosts=lambda: written).handle(host.request(mode="install"))

    assert held.reason == "serve-restart-held"
    assert _installed_env(host)["LAB_WORK_MAX_UNITS"] == "6"
    assert _serve_restarts(host) == []
    # Nothing is written and then put back: systemd is not asked to read anything again.
    assert ["systemctl", "--user", "daemon-reload"] not in host.commands


def test_a_stopping_serve_holding_a_unit_is_not_restarted_for_unchanged_files(
    tmp_path: Path,
) -> None:
    host = _installed_and_running(tmp_path)
    host.active = "deactivating\n"
    _mark(host, SERVE_PID)

    result = host.handler().handle(host.request(mode="install"))

    assert result.reason == "serve-restart-held"
    assert _serve_restarts(host) == []
    assert _installed_env(host)["LAB_WORK_MAX_UNITS"] == "6"


async def test_launchd_rechecks_after_writing_before_it_unloads_the_serve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = MacHost(tmp_path)
    host.handler().handle(host.plist_request(mode="install"))
    path = next((host.home / "Library/LaunchAgents").iterdir())
    before = path.read_bytes()
    written = await _written_table(host, 7)
    host.commands.clear()
    answer = host.run

    def late_child(
        argv: Sequence[str], cwd: Path | None = None, unset: Sequence[str] = ()
    ) -> subprocess.CompletedProcess[str]:
        if argv[0] == "pgrep" and path.read_bytes() != before:
            host.children = 1
        return answer(argv, cwd, unset)

    monkeypatch.setattr(host, "run", late_child)
    held = host.handler(hosts=lambda: written).handle(
        host.plist_request(mode="install")
    )

    assert held.reason == "serve-restart-held"
    assert not host.launchctl("bootout")
    assert not host.launchctl("bootstrap")
    assert path.read_bytes() == before
    monkeypatch.setattr(host, "run", answer)
    host.children = 0
    applied = host.handler(hosts=lambda: written).handle(
        host.plist_request(mode="install")
    )
    assert applied.changed
    assert len(host.launchctl("bootstrap")) == 1
    assert path.read_bytes() != before


@pytest.mark.parametrize(
    ("main_pid", "children", "reason"),
    [("", 0, "serve-restart-held"), ("?", 0, "serve-restart-held"), ("0", 1, "")],
)
async def test_the_serves_process_id_decides_before_its_processes_are_counted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    main_pid: str,
    children: int,
    reason: str,
) -> None:
    """A process id that cannot be read counts as busy; a serve with no process holds nothing."""
    host = _installed_and_running(tmp_path)
    written = await _written_table(host, 7)
    host.children = children
    answer = host.run

    def _main_pid(
        argv: Sequence[str], cwd: Path | None = None, unset: Sequence[str] = ()
    ) -> subprocess.CompletedProcess[str]:
        if "MainPID" in argv:
            return subprocess.CompletedProcess(list(argv), 0, f"{main_pid}\n", "")
        return answer(argv, cwd, unset)

    monkeypatch.setattr(host, "run", _main_pid)

    result = host.handler(hosts=lambda: written).handle(host.request(mode="install"))

    assert result.reason == reason
    assert _installed_env(host)["LAB_WORK_MAX_UNITS"] == ("6" if reason else "7")


@pytest.mark.parametrize(
    ("held_is", "reason"),
    [("a-file", "serve-restart-held"), ("a-mark-gone-while-read", "")],
)
async def test_a_mark_directory_that_cannot_be_listed_is_busy_and_a_vanished_mark_is_not(
    tmp_path: Path, held_is: str, reason: str
) -> None:
    host = _installed_and_running(tmp_path)
    written = await _written_table(host, 7)
    held = Path(_installed_env(host)["LAB_WORK_ROOT"]) / "held"
    if held_is == "a-file":
        held.write_text("not a directory")
    else:
        held.mkdir(parents=True)
        (held / "unit-1").symlink_to(held / "gone")

    result = host.handler(hosts=lambda: written).handle(host.request(mode="install"))

    assert result.reason == reason


async def test_an_empty_mark_counts_as_busy(tmp_path: Path) -> None:
    host = _installed_and_running(tmp_path)
    written = await _written_table(host, 7)
    _mark(host, "")

    held = host.handler(hosts=lambda: written).handle(host.request(mode="install"))

    assert held.reason == "serve-restart-held"
    assert _installed_env(host)["LAB_WORK_MAX_UNITS"] == "6"


@pytest.mark.parametrize("installed_plist", ["names-an-older-root", "is-unreadable"])
def test_launchd_reads_the_work_root_of_the_installed_property_list(
    tmp_path: Path, installed_plist: str
) -> None:
    host = MacHost(tmp_path)
    host.handler().handle(host.plist_request(mode="install"))
    path = next((host.home / "Library/LaunchAgents").iterdir())
    old_root = tmp_path / "old-work"
    pid = host.handler()._serve_pid(path.name.removesuffix(".plist"))
    (old_root / "held").mkdir(parents=True)
    (old_root / "held" / "unit-1").write_text(str(pid))
    if installed_plist == "is-unreadable":
        path.write_bytes(b"not a property list")
    else:
        current = str(host.home / "lab-run").encode()
        assert current in path.read_bytes()
        path.write_bytes(path.read_bytes().replace(current, str(old_root).encode()))

    result = host.handler().handle(host.plist_request(mode="install"))

    held = installed_plist == "names-an-older-root"
    assert result.reason == ("serve-restart-held" if held else "")


def test_a_mark_under_the_work_root_about_to_be_written_holds_a_serve_with_no_environment_file(
    tmp_path: Path,
) -> None:
    """With no installed file to read a root from, the root the install would write is the one looked at."""
    host = _installed_and_running(tmp_path)
    _mark(host, SERVE_PID)
    (host.home / ".config/app" / SERVE_ENV).unlink()

    result = host.handler().handle(host.request(mode="install"))

    assert result.reason == "serve-restart-held"
    assert _serve_restarts(host) == []


def test_a_held_mark_holds_a_serve_that_is_only_behind_its_clone(
    tmp_path: Path,
) -> None:
    host = _installed_and_running(tmp_path)
    _mark(host, SERVE_PID)
    host.head_time = host.started + 1

    result = host.handler().handle(host.request(mode="install"))

    assert result.reason == "serve-restart-held"
    assert f"held: {SERVE_UNIT} runs lab work units and started before" in result.stdout
    assert _serve_restarts(host) == []


@pytest.mark.parametrize("why_looked_at", ["no-property-list", "behind-its-clone"])
def test_launchd_holds_a_marked_serve_under_the_root_about_to_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, why_looked_at: str
) -> None:
    host = MacHost(tmp_path)
    host.handler().handle(host.plist_request(mode="install"))
    path = next((host.home / "Library/LaunchAgents").iterdir())
    pid = host.handler()._serve_pid(path.name.removesuffix(".plist"))
    held = host.home / "lab-run" / "held"
    held.mkdir(parents=True, exist_ok=True)
    (held / "unit-1").write_text(str(pid))
    if why_looked_at == "no-property-list":
        path.unlink()
    else:
        monkeypatch.setattr(
            HandlerServeUnits, "_launchd_behind_clone", lambda *_args: True
        )
    host.commands.clear()

    result = host.handler().handle(host.plist_request(mode="install"))

    assert result.reason == "serve-restart-held"
    assert not host.launchctl("bootout")
    assert not host.launchctl("kickstart")


def test_the_serve_handler_and_the_installer_declare_one_mark_directory() -> None:
    declared = load_contract(NODE_DIR / "contract.yaml")["unit"]["held_directory"]
    assert declared == HandlerLabWorkUnitEffect.held_mark_directory()


class _Reader:
    def read(self, tools: list[str]) -> HostReading:
        return HostReading(
            cores=8, load1=1.0, mem_available_bytes=16 * 1024**3, tools=("git",)
        )


def _serving(root: Path, bus: EventBusInmemory) -> HandlerLabWorkUnitEffect:
    return HandlerLabWorkUnitEffect.serving(
        bus,
        "h1",
        root / "work",
        allowed_owners=("OmniNode-ai",),
        allowed_executables=(Path(sys.executable).name,),
    )


async def test_a_serve_keeps_its_mark_until_the_units_receipt_is_published(
    origin: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, sha = origin
    held = root / "work" / "held"
    seen = root / "seen"
    command = (
        "import pathlib; "
        f"pathlib.Path({str(seen)!r}).write_text("
        f"next(pathlib.Path({str(held)!r}).iterdir()).read_text())"
    )
    removals: list[int] = []
    remove = shutil.rmtree

    def _remove(path: Path, ignore_errors: bool = False) -> None:
        removals.append(len(list(held.iterdir())))
        remove(path, ignore_errors=ignore_errors)

    monkeypatch.setattr(shutil, "rmtree", _remove)
    bus = EventBusInmemory(environment="local", group="held-mark-test")
    await bus.start()
    handler = _serving(root, bus)
    # The real runner, fetching from the local repository instead of GitHub.
    monkeypatch.setattr(handler, "_runner", runner.executor(root))
    host = LabWorkHost(bus, handler, HandlerHostCapacityAdvertiseEffect(_Reader()))
    caller = LabWorkCaller(bus, wait_slack_seconds=30)
    receipts: list[int] = []
    publish = bus.publish

    async def _publish(topic: str, *args: object, **kwargs: object) -> object:
        if topic == host.topics.success:
            receipts.append(len(list(held.glob("*"))))
        return await publish(topic, *args, **kwargs)

    monkeypatch.setattr(bus, "publish", _publish)
    await host.start(advertise=False)
    await caller.start()
    try:
        receipt = await asyncio.wait_for(
            caller.dispatch(runner.unit(sha, command, kind="other")), 30
        )
        await asyncio.wait_for(host.drain(), 30)
    finally:
        await caller.stop()
        await host.stop()
        await bus.close()

    assert receipt.exit_code == 0, receipt.detail
    assert seen.read_text() == str(os.getpid())
    assert set(removals) == {1}
    assert receipts == [1]
    assert list(held.iterdir()) == []


async def test_a_unit_whose_handler_raises_is_held_until_its_failure_is_published(
    origin: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, sha = origin
    held = root / "work" / "held"
    bus = EventBusInmemory(environment="local", group="held-mark-failure-test")
    await bus.start()
    handler = _serving(root, bus)

    async def _raise(request: object) -> object:
        raise RuntimeError("the runner broke")

    monkeypatch.setattr(handler, "handle", _raise)
    host = LabWorkHost(bus, handler, HandlerHostCapacityAdvertiseEffect(_Reader()))
    caller = LabWorkCaller(bus, wait_slack_seconds=30)
    failures: list[int] = []
    publish = bus.publish

    async def _publish(topic: str, *args: object, **kwargs: object) -> object:
        if topic == host.topics.failure:
            failures.append(len(list(held.glob("*"))))
        return await publish(topic, *args, **kwargs)

    monkeypatch.setattr(bus, "publish", _publish)
    await host.start(advertise=False)
    await caller.start()
    try:
        await asyncio.wait_for(caller.dispatch(runner.unit(sha, kind="other")), 30)
        await asyncio.wait_for(host.drain(), 30)
    finally:
        await caller.stop()
        await host.stop()
        await bus.close()

    assert failures == [1]
    assert list(held.iterdir()) == []


async def test_admission_marks_each_delivery_before_enqueue_and_releases_only_that_message(
    tmp_path: Path,
) -> None:
    handler = _serving(tmp_path, EventBusInmemory())
    gate = HandlerLabPlaceAdmissionEffect().serving(
        HandlerNodeLabPlaceAdmission().handle, handler, 1
    )
    held = tmp_path / "work" / "held"
    request = runner.unit("a" * 40, kind="test", work_unit_id="unit-twice")
    first = SimpleNamespace(value=request.model_dump_json().encode())
    second = SimpleNamespace(value=first.value)
    queued: list[object] = []

    async def enqueue(message: object) -> None:
        queued.append(message)
        marks = list(held.glob(f"{request.work_unit_id}.*"))
        assert len(marks) == len(queued)
        assert {mark.read_text() for mark in marks} == {str(os.getpid())}

    await gate.arrive(first, enqueue)
    await gate.arrive(second, enqueue)
    assert queued == [first, second]
    # Keep the contexts alive so garbage collection cannot stand in for release.
    contexts = gate._marks.copy()
    assert set(contexts) == {id(first), id(second)}
    gate.release(first)
    gate.release(first)
    assert list(gate._marks) == [id(second)]
    assert len(list(held.iterdir())) == 1
    gate.release(second)
    assert not gate._marks
    assert list(held.iterdir()) == []


@pytest.mark.parametrize("error", [asyncio.QueueFull, asyncio.CancelledError])
async def test_admission_releases_a_mark_if_the_queue_does_not_accept_the_message(
    tmp_path: Path, error: type[BaseException]
) -> None:
    handler = _serving(tmp_path, EventBusInmemory())
    gate = HandlerLabPlaceAdmissionEffect().serving(
        HandlerNodeLabPlaceAdmission().handle, handler, 1
    )
    held = tmp_path / "work" / "held"
    gate.published(1, "")
    request = runner.unit("a" * 40, kind="test", start_now=gate.token)
    message = SimpleNamespace(
        value=json.dumps(
            {"envelope_id": "command-one", "payload": request.model_dump(mode="json")}
        ).encode()
    )

    async def reject(_: object) -> None:
        assert len(list(held.iterdir())) == 1
        raise error

    with pytest.raises(error):
        await gate.arrive(message, reject)
    assert list(held.iterdir()) == []
    queue: asyncio.Queue[object] = asyncio.Queue()
    await gate.arrive(message, queue.put)
    assert queue.get_nowait() is message
    assert len(list(held.iterdir())) == 1
    gate.release(message)
    assert list(held.iterdir()) == []


async def test_admission_does_not_mark_a_foreign_or_malformed_unit(
    tmp_path: Path,
) -> None:
    handler = _serving(tmp_path, EventBusInmemory())
    gate = HandlerLabPlaceAdmissionEffect().serving(
        HandlerNodeLabPlaceAdmission().handle, handler, 1
    )
    foreign = runner.unit("a" * 40, target_host="another-worker")
    queue: asyncio.Queue[object] = asyncio.Queue()
    for payload in (foreign.model_dump_json().encode(), b'{"target_host":"h1"}'):
        message = SimpleNamespace(value=payload)
        await gate.arrive(message, queue.put)
        assert queue.get_nowait() is message
        assert not (tmp_path / "work" / "held").exists()
        gate.release(message)


def test_a_mark_that_cannot_be_written_never_stops_the_unit(tmp_path: Path) -> None:
    handler = _serving(tmp_path, EventBusInmemory())
    (tmp_path / "work").mkdir()
    (tmp_path / "work" / "held").write_text("a file where the directory belongs")
    ran: list[str] = []

    with handler.holding("unit-1"):
        ran.append("unit-1")

    assert ran == ["unit-1"]


def test_a_handler_that_serves_no_work_root_marks_nothing(tmp_path: Path) -> None:
    handler = HandlerLabWorkUnitEffect("h1", runner.executor(tmp_path))

    with handler.holding("unit-1"):
        pass

    assert not (tmp_path / "work" / "held").exists()
