# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled clean-up of a host asks the folder read once, prints it whole and removes nothing with it.

Every host row, process table, container answer and folder here is fixture data under a temporary folder.
"""

from __future__ import annotations

import json
import os
import socket
import stat
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_host_retention_effect import runtime_host_retention_tick
from omnimarket.nodes.node_host_retention_effect.handlers import (
    handler_host_folder_read as reading,
)
from omnimarket.nodes.node_host_retention_effect.handlers import (
    handler_host_folder_read_report as report,
)
from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    HandlerHostRetention,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_folder_read import (
    ModelHostFolderReadRequest,
    ModelHostFolderReadResult,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelHostRetention,
    ModelHostRetentionRequest,
    ModelHostRetentionResult,
)
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    make_ports,
    overlay_file,
    scratch_class,
)

pytestmark = pytest.mark.unit

_PIN = "ONEX_HOST_RETENTION_OVERLAY"
_ROOTS = "ONEX_SKILL_OVERLAY_ROOTS"
_NODE = "node_host_retention_effect"


@pytest.fixture(autouse=True)
def only_this_tests_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.startswith("ONEX_SETTINGS_STORE") or name in (_PIN, _ROOTS):
            monkeypatch.delenv(name)
    for name in ("HOME", "ONEX_STATE_DIR", "OMNI_HOME", "OMNIBASE_PATH"):
        folder = tmp_path / "env" / name
        folder.mkdir(parents=True)
        monkeypatch.setenv(name, str(folder))
    monkeypatch.setenv("ONEX_HOST_NAME", "pool-a")
    # No check here asks this machine's container engine: the one on PATH lists no container.
    _fake_docker(tmp_path, monkeypatch, "exit 0\n")


class _Publisher:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def publish(self, **event: Any) -> bool:
        self.sent.append(event)
        return True


def _no_host_readings(monkeypatch: pytest.MonkeyPatch) -> None:
    """The production wiring is exercised, and no live process or container of this machine is read."""
    monkeypatch.setattr(runtime_host_retention_tick, "use_idle_io", lambda: None)
    monkeypatch.setattr(
        reading, "_read_processes", lambda *_: reading._Reading("processes")
    )
    monkeypatch.setattr(
        reading,
        "_read_containers",
        lambda *_: reading._Reading("containers", covers_below=True),
    )


def _quiet_pass(monkeypatch: pytest.MonkeyPatch, order: list[str]) -> None:
    def handle(
        self: HandlerHostRetention, request: ModelHostRetentionRequest
    ) -> ModelHostRetentionResult:
        order.append(f"pass {request.classes[0]}")
        return ModelHostRetentionResult(host="pool-a", dry_run=False, status="ok")

    monkeypatch.setattr(HandlerHostRetention, "handle", handle)


def _tree(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    """A scratch root holding one invented folder, with unit and lane roots that exist.

    The read lists beside each declared path, so the row declares the folder itself and ``scratch`` is its parent.
    """
    base = tmp_path.resolve() / "host"
    root = base / "scratch"
    (root / "old").mkdir(parents=True)
    (root / "old" / "f").write_bytes(b"x" * 100)
    for name in ("units", "runs"):
        (base / name).mkdir()
    fields = {
        "age_classes": [scratch_class(root / "old")],
        "unit_roots": [str(base / "units")],
        "lane_run_roots": [str(base / "runs")],
    }
    return root, fields


def _events(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def _folder_read(events: list[dict[str, Any]]) -> dict[str, Any]:
    found = [event for event in events if event.get("event") == "folder_read"]
    assert len(found) == 1, f"one folder_read line, got {len(found)}: {events}"
    return found[0]


def _setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str, fields: dict[str, Any]
) -> None:
    at = tmp_path / "setting"
    at.mkdir()
    if state == "absent":
        return
    path = at / "overlay.yaml"
    if state == "unreadable":
        path.mkdir()
    elif state == "empty":
        path.write_text("")
    else:
        name = "pool-b" if state == "misspelt" else "pool-a"
        path.write_text(
            yaml.safe_dump(
                {"hosts": [{"name": name, "docker_timeout_seconds": 5, **fields}]}
            )
        )
    monkeypatch.setenv(_PIN, str(path))


@pytest.mark.parametrize(
    ("state", "status"),
    [
        ("absent", "refused"),
        ("unreadable", "refused"),
        ("empty", "refused"),
        ("misspelt", "no_parents_declared"),
        ("stored", "ok"),
    ],
)
def test_the_scheduled_entry_prints_one_folder_read_in_every_setting_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    state: str,
    status: str,
) -> None:
    _no_host_readings(monkeypatch)
    order: list[str] = []
    _quiet_pass(monkeypatch, order)
    root, fields = _tree(tmp_path)
    _setting(tmp_path, monkeypatch, state, fields)

    code = runtime_host_retention_tick.main([], publisher=_Publisher())

    events = _events(capsys)
    answer = _folder_read(events)
    assert (code, answer["status"]) == (0, status)
    assert events[-1] == answer, "the read's line comes after the pass's line"
    assert (root / "old" / "f").exists()
    if state == "stored":
        assert [f["path"] for f in answer["unused"]] == [str(root / "old")]
        one = answer["unused"][0]
        assert one["bytes_apparent"] == 100
        assert one["bytes_would_come_back"] > 0
        assert answer["counts"] == {
            "unused": 1,
            "used": 0,
            "blocked": 0,
            "not_seen": 0,
        }
        assert answer["processes_not_read"] == 0
    else:
        assert answer["unused"] == []
    if state == "absent":
        assert any("no parents declared" in text for text in answer["refusals"])


def test_the_real_pass_that_refuses_still_prints_the_read_and_keeps_its_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _no_host_readings(monkeypatch)
    publisher = _Publisher()

    code = runtime_host_retention_tick.main([], publisher=publisher)

    events = _events(capsys)
    assert code == runtime_host_retention_tick.EXIT_REFUSED
    assert _folder_read(events)["status"] == "refused"
    assert len(publisher.sent) == 1


def test_the_read_is_asked_after_every_class_of_the_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _no_host_readings(monkeypatch)
    order: list[str] = []
    _quiet_pass(monkeypatch, order)

    def handle(
        self: reading.HandlerHostFolderRead, request: ModelHostFolderReadRequest
    ) -> ModelHostFolderReadResult:
        order.append("read")
        return ModelHostFolderReadResult(host="pool-a", status="no_parents_declared")

    monkeypatch.setattr(reading.HandlerHostFolderRead, "handle", handle)

    runtime_host_retention_tick.main([], publisher=_Publisher())

    assert order == [
        f"pass {c}" for c in runtime_host_retention_tick._DEFAULT_CLASSES
    ] + ["read"]
    capsys.readouterr()


@pytest.mark.parametrize("failure", [OSError("gone"), ZeroDivisionError("odd")])
def test_a_read_that_fails_is_a_named_line_and_changes_no_exit_and_no_pass_line(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: Exception,
) -> None:
    _no_host_readings(monkeypatch)
    _quiet_pass(monkeypatch, [])

    def handle(self: Any, request: Any) -> Any:
        raise failure

    monkeypatch.setattr(reading.HandlerHostFolderRead, "handle", handle)

    code = runtime_host_retention_tick.main([], publisher=_Publisher())

    events = _events(capsys)
    assert code == 0
    assert events[0]["status"] == "ok"
    answer = _folder_read(events)
    assert answer["status"] == "failed"
    assert type(failure).__name__ in answer["detail"]


@pytest.mark.parametrize(("spent", "left"), [(100.0, 3490.0), (3590.0, None)])
def test_the_read_gets_only_what_the_pass_left_of_the_entry_time(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    spent: float,
    left: float | None,
) -> None:
    _no_host_readings(monkeypatch)
    now = [0.0]
    budgets: list[float] = []

    def pass_handle(self: Any, request: ModelHostRetentionRequest) -> Any:
        now[0] += spent / len(runtime_host_retention_tick._DEFAULT_CLASSES)
        return ModelHostRetentionResult(host="pool-a", dry_run=False, status="ok")

    def read_handle(self: Any, request: ModelHostFolderReadRequest) -> Any:
        budgets.append(request.class_budget_seconds)
        return ModelHostFolderReadResult(host="pool-a", status="no_parents_declared")

    monkeypatch.setattr(HandlerHostRetention, "handle", pass_handle)
    monkeypatch.setattr(reading.HandlerHostFolderRead, "handle", read_handle)

    monkeypatch.setattr(time, "monotonic", lambda: now[0])

    runtime_host_retention_tick.main([], publisher=_Publisher())

    answer = _folder_read(_events(capsys))
    if left is None:
        assert budgets == []
        assert answer["status"] == "not_run"
    else:
        assert budgets == [pytest.approx(left)]


def test_a_tick_that_names_its_class_asks_no_folder_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _no_host_readings(monkeypatch)
    _quiet_pass(monkeypatch, [])

    runtime_host_retention_tick.main(["--class", "uv_cache"], publisher=_Publisher())

    assert [e for e in _events(capsys) if e.get("event") == "folder_read"] == []


# --- the reading itself -------------------------------------------------------------------------------------------


def _read(
    tmp_path: Path,
    fields: dict[str, Any],
    *,
    budget: float = 0,
    references: Callable[[], Any] = ProcessReferences,
    ports: Any = None,
    **row: Any,
) -> ModelHostFolderReadResult:
    at = tmp_path / "pinned"
    at.mkdir(exist_ok=True)
    handler = reading.HandlerHostFolderRead(references=references, ports=ports)
    return handler.handle(
        ModelHostFolderReadRequest(
            host_name="pool-a",
            overlay_file=overlay_file(at, **fields, **row),
            class_budget_seconds=budget,
        )
    )


def _fake_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str) -> None:
    binary = tmp_path / "bin" / "docker"
    binary.parent.mkdir(exist_ok=True)
    binary.write_text("#!/bin/sh\n" + script)
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{binary.parent}{os.pathsep}{os.environ['PATH']}")


def test_a_folder_under_a_running_containers_mounted_parent_is_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, fields = _tree(tmp_path)
    mounts = json.dumps([{"Source": str(root)}])
    _fake_docker(
        tmp_path,
        monkeypatch,
        f"case $1 in ps) echo c1;; inspect) echo '{mounts}';; esac\n",
    )

    result = _read(tmp_path, fields)

    assert [(f.path, f.result) for f in result.folders] == [(str(root / "old"), "used")]


def test_an_empty_pinned_settings_file_is_refused_and_no_other_source_is_tried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, fields = _tree(tmp_path)
    under_roots = tmp_path / "roots" / _NODE
    under_roots.mkdir(parents=True)
    Path(overlay_file(under_roots, **fields)).rename(under_roots / "overlay.yaml")
    monkeypatch.setenv(_ROOTS, str(tmp_path / "roots"))
    empty = tmp_path / "empty.yaml"
    empty.write_text("")

    result = reading.HandlerHostFolderRead(
        references=ProcessReferences, ports=make_ports()
    ).handle(
        ModelHostFolderReadRequest(
            host_name="pool-a", overlay_file=str(empty), class_budget_seconds=0
        )
    )

    assert (result.status, result.folders) == ("refused", ())


@pytest.mark.parametrize("budget", [0.0, 60.0])
def test_the_rows_container_time_limit_bounds_a_command_that_does_not_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, budget: float
) -> None:
    _, fields = _tree(tmp_path)
    _fake_docker(tmp_path, monkeypatch, "exec sleep 8\n")

    started = time.monotonic()
    result = _read(tmp_path, fields, budget=budget, docker_timeout_seconds=0.5)

    assert time.monotonic() - started < 6
    assert [(f.result, f.reason) for f in result.folders] == [
        ("not_seen", "not_read:containers")
    ]


def _returns_in_time(path: Path, call: Callable[[], reading._Reading]) -> Any:
    """Run one reader; a reader blocked on the pipe at ``path`` is released and the check fails."""
    found: list[reading._Reading] = []
    thread = threading.Thread(target=lambda: found.append(call()), daemon=True)
    thread.start()
    thread.join(5)
    if thread.is_alive():
        os.close(os.open(path, os.O_WRONLY | os.O_NONBLOCK))
        thread.join(5)
        pytest.fail(f"the reader blocked on the pipe at {path.name}")
    return found[0]


def _row(**fields: Any) -> ModelHostRetention:
    return ModelHostRetention.model_validate(
        {
            "name": "pool-a",
            "docker_timeout_seconds": 5,
            "age_classes": [scratch_class(Path("/nowhere/scratch"))],
            **fields,
        }
    )


def test_a_pipe_as_a_unit_file_is_not_complete_and_does_not_block(
    tmp_path: Path,
) -> None:
    units = tmp_path / "units"
    units.mkdir()
    os.mkfifo(units / "a.service")
    deadline = reading._Deadline(time.monotonic, None)

    found = _returns_in_time(
        units / "a.service", lambda: reading._read_units((str(units),), deadline)
    )

    assert found.not_read == [f"unit file {units / 'a.service'}"]


def test_a_socket_as_a_unit_file_is_not_complete(tmp_path: Path) -> None:
    units = tmp_path / "u"
    units.mkdir()
    listener = socket.socket(socket.AF_UNIX)
    monkey = os.getcwd()
    try:
        os.chdir(units)
        listener.bind("a.service")
    finally:
        os.chdir(monkey)

    found = reading._read_units((str(units),), reading._Deadline(time.monotonic, None))

    listener.close()
    assert found.not_read == [f"unit file {units / 'a.service'}"]


def test_a_unit_masked_by_a_link_to_the_null_device_holds_no_words(
    tmp_path: Path,
) -> None:
    units = tmp_path / "units"
    units.mkdir()
    (units / "a.service").symlink_to("/dev/null")

    found = reading._read_units((str(units),), reading._Deadline(time.monotonic, None))

    assert found.not_read == []


def test_a_pipe_as_a_receipt_is_not_complete_and_does_not_block(
    tmp_path: Path,
) -> None:
    receipts = tmp_path / "receipts"
    (receipts / "lane-a").mkdir(parents=True)
    pipe = receipts / "lane-a" / "r.json"
    os.mkfifo(pipe)
    deadline = reading._Deadline(time.monotonic, None)

    found = _returns_in_time(
        pipe,
        lambda: reading._read_lanes(_row(receipt_roots=[str(receipts)]), deadline),
    )

    assert found.not_read == [f"receipt {pipe}"]


def test_a_pipe_as_a_process_id_file_is_not_complete_and_does_not_block(
    tmp_path: Path,
) -> None:
    run = tmp_path / "runs" / "rlane-x-abc123"
    run.mkdir(parents=True)
    os.mkfifo(run / "run.pid")
    deadline = reading._Deadline(time.monotonic, None)

    found = _returns_in_time(
        run / "run.pid",
        lambda: reading._read_lanes(
            _row(lane_run_roots=[str(tmp_path / "runs")]), deadline
        ),
    )

    assert found.not_read == [f"process id file of {run}"]


@pytest.mark.parametrize("root", ["unit_roots", "lane_run_roots", "receipt_roots"])
def test_a_declared_root_that_does_not_exist_is_named_and_nothing_is_unused(
    tmp_path: Path, root: str
) -> None:
    _, fields = _tree(tmp_path)
    absent = str(tmp_path / "misspelt")
    fields[root] = [absent]

    result = _read(tmp_path, fields, ports=None)

    source = "units" if root == "unit_roots" else "lanes"
    assert [f.result for f in result.folders] == ["not_seen"]
    assert source in result.folders[0].reason
    row = _row(**{root: [absent]})
    deadline = reading._Deadline(time.monotonic, None)
    found = (
        reading._read_units(row.unit_roots, deadline)
        if root == "unit_roots"
        else reading._read_lanes(row, deadline)
    )
    assert f"{absent} does not exist" in " ".join(found.not_read)


class _Arrives:
    """Nothing uses the folder at the first look; a process does at every later one."""

    def __init__(self, later: ProcessReferences) -> None:
        self.later = later
        self.looks = 0

    def __call__(self) -> ProcessReferences:
        self.looks += 1
        return ProcessReferences() if self.looks == 1 else self.later


def test_a_process_that_enters_a_folder_after_the_first_look_counts(
    tmp_path: Path,
) -> None:
    root, fields = _tree(tmp_path)
    refs = _Arrives(ProcessReferences(directories=[root / "old"]))

    result = _read(tmp_path, fields, references=refs, ports=make_ports())

    assert [f.result for f in result.folders] == ["used"]


def test_a_file_held_through_an_outside_name_after_the_first_look_counts(
    tmp_path: Path,
) -> None:
    root, fields = _tree(tmp_path)
    outside = tmp_path / "outside-name"
    os.link(root / "old" / "f", outside)
    refs = _Arrives(ProcessReferences(blobs=[str(outside)]))

    result = _read(tmp_path, fields, references=refs, ports=make_ports())

    assert [f.result for f in result.folders] == ["used"]


def test_a_second_look_that_fails_leaves_the_folder_not_seen(tmp_path: Path) -> None:
    _, fields = _tree(tmp_path)
    looks: list[int] = []

    def refs() -> ProcessReferences | None:
        looks.append(1)
        return ProcessReferences() if len(looks) == 1 else None

    result = _read(tmp_path, fields, references=refs, ports=make_ports())

    assert [(f.result, f.reason) for f in result.folders] == [
        ("not_seen", "not_read:processes")
    ]


def test_the_processes_that_refused_a_read_are_counted_once_and_no_name_is_printed(
    tmp_path: Path,
) -> None:
    _, fields = _tree(tmp_path)

    result = _read(
        tmp_path,
        fields,
        references=lambda: ProcessReferences(unreadable=[11, 12]),
        ports=make_ports(),
    )
    line = report._line_of(result)

    assert line["processes_not_read"] == 2
    assert line["not_seen_reasons"] == {"not_read:processes": 1}
    assert line["counts"] == {"unused": 0, "used": 0, "blocked": 0, "not_seen": 1}


def test_an_unreadable_process_table_is_not_counted_as_zero_processes(
    tmp_path: Path,
) -> None:
    _, fields = _tree(tmp_path)

    result = _read(tmp_path, fields, references=lambda: None, ports=make_ports())

    assert report._line_of(result)["processes_not_read"] is None


def test_a_blocked_folder_is_counted_with_why(tmp_path: Path) -> None:
    root, fields = _tree(tmp_path)
    (root / "old" / ".git").mkdir()

    line = report._line_of(_read(tmp_path, fields, ports=make_ports()))

    assert line["counts"]["blocked"] == 1
    assert line["blocked_reasons"] == {
        "has_nested_git": 1,
        "has_protected_name": 1,
    }
    assert [f["scope"] for f in line["unused"]] == ["blocked"]


# --- the list through the scheduled entry: two folders, their sizes, and listings that fail ------------------------


def _two_unused(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    """The tree of ``_tree`` with a second folder of another size beside the first."""
    root, fields = _tree(tmp_path)
    (root / "older").mkdir()
    (root / "older" / "g").write_bytes(b"y" * 9000)
    return root, fields


def _scheduled_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    fields: dict[str, Any],
) -> dict[str, Any]:
    _no_host_readings(monkeypatch)
    _quiet_pass(monkeypatch, [])
    _setting(tmp_path, monkeypatch, "stored", fields)
    code = runtime_host_retention_tick.main([], publisher=_Publisher())
    assert code == 0, "the scheduled entry ends well"
    return _folder_read(_events(capsys))


def _allocated(folder: Path) -> int:
    """The blocks the folder and everything below it take on the disk."""
    return sum(p.lstat().st_blocks * 512 for p in (folder, *folder.rglob("*")))


class _FailsAfterOne:
    """A folder listing that hands over one entry and then fails."""

    def __init__(self, listing: Any) -> None:
        self._listing = listing
        self._given = False

    def __enter__(self) -> _FailsAfterOne:
        return self

    def __exit__(self, *exc: object) -> None:
        self._listing.close()

    def __iter__(self) -> _FailsAfterOne:
        return self

    def __next__(self) -> Any:
        if self._given:
            raise OSError("the listing failed part way")
        self._given = True
        return next(self._listing)


def _fail_listing_of(monkeypatch: pytest.MonkeyPatch, folder: Path) -> list[int]:
    """Every listing of an open handle on ``folder`` fails part way; the returned list records each one."""
    real = os.scandir
    wanted = (folder.lstat().st_dev, folder.lstat().st_ino)
    failed: list[int] = []

    def scandir(target: Any = ".") -> Any:
        if isinstance(target, int):
            info = os.fstat(target)
            if (info.st_dev, info.st_ino) == wanted:
                failed.append(target)
                return _FailsAfterOne(real(target))
        return real(target)

    monkeypatch.setattr(os, "scandir", scandir)
    return failed


def test_every_unused_folder_is_listed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root, fields = _two_unused(tmp_path)

    answer = _scheduled_read(tmp_path, monkeypatch, capsys, fields)

    assert sorted(f["path"] for f in answer["unused"]) == [
        str(root / "old"),
        str(root / "older"),
    ], "both unused folders are listed"
    assert answer["counts"]["unused"] == 2, "the count matches the list"


def test_each_unused_folder_has_its_apparent_size_and_the_bytes_that_come_back(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root, fields = _two_unused(tmp_path)

    answer = _scheduled_read(tmp_path, monkeypatch, capsys, fields)

    sizes = {
        f["path"]: (f["bytes_apparent"], f["bytes_would_come_back"])
        for f in answer["unused"]
    }
    expected = {
        str(root / "old"): (100, _allocated(root / "old")),
        str(root / "older"): (9000, _allocated(root / "older")),
    }
    assert all(a != b for a, b in expected.values()), (
        "the two sizes differ on this disk"
    )
    assert sizes == expected, "apparent size and bytes that come back, per folder"


def test_a_folder_holding_an_entry_whose_size_cannot_be_read_is_not_seen(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root, fields = _two_unused(tmp_path)
    closed = root / "old" / "closed"
    closed.mkdir()
    (closed / "held").write_bytes(b"z")
    closed.chmod(0o400)  # its names can be listed, and no entry in it can be looked at

    try:
        answer = _scheduled_read(tmp_path, monkeypatch, capsys, fields)
    finally:
        closed.chmod(0o700)

    assert [f["path"] for f in answer["unused"]] == [str(root / "older")], (
        "a folder with an unreadable size is not unused"
    )
    assert answer["not_seen_reasons"] == {"unreadable": 1}, "it is named as not seen"


def test_a_folder_whose_listing_fails_part_way_is_not_seen(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root, fields = _two_unused(tmp_path)
    failed = _fail_listing_of(monkeypatch, root / "old")

    answer = _scheduled_read(tmp_path, monkeypatch, capsys, fields)

    assert failed, "the failing listing was asked"
    assert [f["path"] for f in answer["unused"]] == [str(root / "older")], (
        "a folder listed only in part is not unused"
    )
    assert answer["not_seen_reasons"] == {"unreadable": 1}, "it is named as not seen"


def test_a_parent_listing_that_fails_part_way_is_reported_incomplete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root, fields = _two_unused(tmp_path)
    failed = _fail_listing_of(monkeypatch, root)

    answer = _scheduled_read(tmp_path, monkeypatch, capsys, fields)

    assert failed, "the failing listing was asked"
    assert answer["parents"] == [
        {"path": str(root), "listing": "incomplete", "reason": "unreadable"}
    ], "a parent listed only in part is not reported complete"
