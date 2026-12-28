# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Planted failures at the real border of each use source, and of the whole list-only folder read.

Every process table, container command, unit folder, lane folder and mount table here is fixture data under a temporary
folder. A source that fails keeps what it had proven and says that it was not read whole.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_host_retention_effect.handlers import (
    handler_host_folder_read as reading,
)
from omnimarket.nodes.node_host_retention_effect.handlers import (
    host_retention_ports as archive_port,
)
from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention_settings import (
    HandlerHostRetentionSettings,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_folder_read import (
    ModelHostFolderReadRequest,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention_settings import (
    ModelHostRetentionSettingsRequest,
)
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    overlay_file,
    scratch_class,
)
from tests.nodes.node_host_retention_effect.test_unused_folder_list_only import (
    _folder,
    _no_path,
    _ports,
    _proc_table,
    _process,
    _read,
    _runner_row,
    _uv_row,
)

pytestmark = pytest.mark.unit

_OTHER = os.getpid() + 5000


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("HOME", "ONEX_STATE_DIR", "OMNI_HOME"):
        folder = tmp_path / "env" / name
        folder.mkdir(parents=True)
        monkeypatch.setenv(name, str(folder))


@pytest.fixture
def base(tmp_path: Path) -> Path:
    folder = tmp_path.resolve() / "vol"
    folder.mkdir()
    return folder


@pytest.fixture
def locked() -> Iterator[list[Path]]:
    paths: list[Path] = []
    yield paths
    for path in paths:
        path.chmod(0o700)


def _close(path: Path, locked: list[Path]) -> None:
    path.chmod(0)
    locked.append(path)


def _no_end() -> Any:
    return reading._Deadline(time.monotonic, None)


def _ended() -> Any:
    return reading._Deadline(lambda: 1.0, 1.0)


def _by_name(result: Any) -> dict[str, Any]:
    return {os.path.basename(folder.path): folder for folder in result.folders}


# --- processes ----------------------------------------------------------------------------------------------------


def _table(tmp_path: Path, named: Path) -> Path:
    proc = _proc_table(tmp_path)
    _process(proc, os.getpid())
    _process(proc, _OTHER, cwd=named)
    return proc


def _processes(proc: Path) -> Any:
    return reading._read_processes(proc, _no_end())


def test_a_whole_process_table_is_complete(tmp_path: Path, base: Path) -> None:
    found = _processes(_table(tmp_path, base))

    assert found.not_read == []
    assert str(base) in found.paths


def test_a_table_that_is_not_the_readers_own_is_not_complete(
    tmp_path: Path, base: Path
) -> None:
    proc = _table(tmp_path, base)
    (proc / "self").unlink()
    (proc / "self").symlink_to("1")

    found = _processes(proc)

    assert found.not_read == ["the table is not the reader's own"]
    assert str(base) in found.paths


def test_a_mounted_table_whose_mounting_was_not_read_is_not_complete(
    tmp_path: Path, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc = _table(tmp_path, base)
    monkeypatch.setattr(os.path, "ismount", lambda path: str(path) == str(proc))

    assert _processes(proc).not_read == ["how the table is mounted was not read"]


def test_a_hidden_table_is_not_complete_though_nothing_refused(
    tmp_path: Path, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    named = _folder(base, "named")
    other = _folder(base, "other")
    proc = _table(tmp_path, named)
    (proc / str(os.getpid()) / "mountinfo").write_text(
        "1 0 8:1 / / rw - ext4 /dev/x rw\n2 1 0:5 / /proc rw - proc proc rw,hidepid=2\n"
    )

    assert _processes(proc).not_read == ["the table hides other users' processes"]
    result = _read(tmp_path, (base,), proc_root=str(proc))
    assert _by_name(result)[named.name].result == "used"
    assert _by_name(result)[other.name].result == "not_seen"


@pytest.mark.parametrize("what", ["cmdline", "environ", "maps", "fd"])
def test_one_unreadable_part_of_a_process_is_not_complete(
    tmp_path: Path, base: Path, locked: list[Path], what: str
) -> None:
    proc = _table(tmp_path, base)
    _close(proc / str(_OTHER) / what, locked)

    found = _processes(proc)

    assert found.not_read == [f"process {_OTHER}: {what}"]
    assert str(base) in found.paths, "what was proven before stays"


def test_a_working_folder_that_cannot_be_read_is_not_complete(
    tmp_path: Path, base: Path
) -> None:
    proc = _table(tmp_path, base)
    (proc / str(_OTHER) / "cwd").unlink()

    assert _processes(proc).not_read == [f"process {_OTHER}: cwd"]


def test_an_ended_process_is_no_failure(tmp_path: Path, base: Path) -> None:
    proc = _table(tmp_path, base)
    (proc / str(_OTHER) / "cwd").unlink()
    (proc / str(_OTHER) / "stat").write_text(f"{_OTHER} (worker) Z 1 1 1\n")

    assert _processes(proc).not_read == []


def test_the_time_ends_between_processes(tmp_path: Path, base: Path) -> None:
    found = reading._read_processes(_table(tmp_path, base), _ended())

    assert found.not_read == ["time ended"]


def test_an_injected_reading_with_refusals_keeps_its_proven_use(
    tmp_path: Path, base: Path
) -> None:
    named = _folder(base, "named")
    other = _folder(base, "other")
    refs = ProcessReferences(directories=[named], unreadable=[_OTHER])

    result = _read(tmp_path, (base,), refs=refs)

    assert _by_name(result)[named.name].result == "used"
    assert _by_name(result)[other.name].result == "not_seen"


@pytest.mark.parametrize(
    "name", ["line\nbreak", os.fsdecode(b"bytes-\xff")], ids=["newline", "not-utf8"]
)
def test_an_environment_value_keeps_its_boundaries_and_bytes(
    tmp_path: Path, base: Path, name: str
) -> None:
    named = base / name
    other = base / "other"
    proc = _proc_table(tmp_path)
    _process(proc, os.getpid())
    entry = _process(proc, _OTHER)
    (entry / "environ").write_bytes(b"DATA=" + os.fsencode(named) + b"\0")

    found = reading._resolve([_processes(proc)], _no_end())

    assert found.proven(str(named), None, [], set())
    assert not found.proven(str(other), None, [], set())


def test_a_process_that_names_an_alias_inside_a_folder_uses_it(
    tmp_path: Path, base: Path
) -> None:
    named = _folder(base, "named/inner").parent
    alias = tmp_path.resolve() / "alias"
    alias.symlink_to(named / "inner")
    refs = ProcessReferences(blobs=[f"tool\nDATA={alias}"])

    assert _by_name(_read(tmp_path, (base,), refs=refs))["named"].result == "used"


def test_a_process_on_an_outside_link_of_an_inside_file_uses_and_blocks(
    tmp_path: Path, base: Path
) -> None:
    folder = _folder(base, "f", a=10)
    outside = tmp_path.resolve() / "outside-link"
    os.link(folder / "a", outside)
    refs = ProcessReferences(blobs=[str(outside)])

    found = _by_name(_read(tmp_path, (base,), refs=refs))["f"]

    assert (found.result, found.scope) == ("used", "blocked")


def _ends_after(checks: int) -> Any:
    """A deadline that is spent from the check after ``checks`` asks on."""
    ticks = iter(range(1, 1_000_000))
    return reading._Deadline(lambda: next(ticks), checks + 1)


def test_a_process_reading_cut_midway_keeps_what_it_had_proven(
    tmp_path: Path, base: Path
) -> None:
    proc = _table(tmp_path, base)
    _process(proc, _OTHER + 1, cwd=base)

    found = reading._read_processes(proc, _ends_after(1))

    assert found.paths.count(str(base)) == 1
    assert found.not_read == ["time ended"]


def test_a_unit_reading_cut_midway_keeps_what_it_had_proven(tmp_path: Path) -> None:
    _unit(tmp_path / "first", "a.service", "ExecStart=/opt/a\n")
    _unit(tmp_path / "second", "b.service", "ExecStart=/opt/b\n")
    roots = (str(tmp_path / "first"), str(tmp_path / "second"))

    found = reading._read_units(roots, _ends_after(1))

    assert found.texts == ["ExecStart=/opt/b\n"]
    assert found.not_read == ["time ended"]


def test_a_lane_reading_cut_midway_keeps_what_it_had_proven(tmp_path: Path) -> None:
    for lane in ("lane-q", "lane-r"):
        _run_folder(tmp_path / "runs", lane, str(os.getpid()))
    row = _lane_row(tmp_path, runs=tmp_path / "runs", receipts=tmp_path / "receipts")

    found = reading._read_lanes(row, _ends_after(1))

    assert len(found.lanes) == 1
    assert found.not_read == ["time ended"]


# --- containers ---------------------------------------------------------------------------------------------------


def _docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str) -> None:
    tools = tmp_path / "tools"
    tools.mkdir()
    program = tools / "docker"
    program.write_text(f"#!/bin/sh\n{script}\n")
    program.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")


def _mounts_line(*sources: str) -> str:
    return json.dumps([{"Source": source} for source in sources])


def _inspecting(tmp_path: Path, lines: list[str], after: str) -> str:
    """A docker that lists two containers and prints ``lines`` for them."""
    printed = tmp_path / "inspect.out"
    printed.write_text("".join(f"{line}\n" for line in lines))
    return f'if [ "$1" = ps ]; then printf "one\\ntwo\\n"; exit 0; fi\ncat {printed}\n{after}'


def test_every_container_answered_is_complete_and_a_newline_stays_one_mount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = [_mounts_line("/a/line\n/b"), _mounts_line("/c")]
    _docker(tmp_path, monkeypatch, _inspecting(tmp_path, lines, "exit 0"))

    found = reading._read_containers(_no_end())

    assert found.not_read == []
    assert found.paths == ["/a/line\n/b", "/c"]


def test_a_failed_list_is_not_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _docker(tmp_path, monkeypatch, "exit 1")

    assert reading._read_containers(_no_end()).not_read == ["container list"]


def test_one_failed_inspection_keeps_the_successful_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _inspecting(tmp_path, [_mounts_line("/c")], "exit 1")
    _docker(tmp_path, monkeypatch, script)

    found = reading._read_containers(_no_end())

    assert found.paths == ["/c"]
    assert found.not_read == ["1 of 2 containers"]


def test_unused_folder_list_only_lists_stopped_containers_with_whole_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = tmp_path / "asked"
    script = f'printf "%s\\n" "$*" >> {asked}\nif [ "$1" = ps ]; then echo one; exit 0; fi\necho "[]"'
    _docker(tmp_path, monkeypatch, script)

    assert reading._read_containers(_no_end()).not_read == []
    assert asked.read_text().splitlines() == [
        "ps -aq --no-trunc",
        "inspect --format {{json .Mounts}} one",
    ]


# A container answer that is only part of the truth, and what the reading says it did not see.
_PARTIAL_ANSWERS = {
    "the-listing-fails-after-its-ids": (
        'if [ "$1" = ps ]; then printf "one\\n"; exit 1; fi\necho "[]"',
        ["container list"],
    ),
    "the-listing-fails-outright": ("exit 1", ["container list"]),
    "one-inspection-fails": (
        'if [ "$1" = ps ]; then printf "one\\ntwo\\n"; exit 0; fi\necho "[]"\nexit 1',
        ["1 of 2 containers"],
    ),
    "a-container-ends-between-both": (
        'if [ "$1" = ps ]; then printf "one\\ntwo\\n"; exit 0; fi\n'
        'echo "[]"\necho "Error: No such object: two" >&2\nexit 1',
        ["1 of 2 containers"],
    ),
    "the-inspection-fails-after-every-line": (
        'if [ "$1" = ps ]; then echo one; exit 0; fi\necho "[]"\nexit 1',
        ["0 of 1 containers"],
    ),
    "one-answer-is-missing-and-the-command-says-well": (
        'if [ "$1" = ps ]; then printf "one\\ntwo\\n"; exit 0; fi\necho "[]"',
        ["1 of 2 containers"],
    ),
}


@pytest.mark.parametrize("name", sorted(_PARTIAL_ANSWERS))
def test_unused_folder_list_only_a_partial_container_answer_is_never_unused(
    tmp_path: Path, base: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    script, unread = _PARTIAL_ANSWERS[name]
    kid = _folder(base, "kid")
    units = tmp_path / "units"
    units.mkdir()
    _docker(tmp_path, monkeypatch, script)
    handler = reading.HandlerHostFolderRead(
        references=ProcessReferences, proc_root=str(tmp_path / "proc")
    )
    request = ModelHostFolderReadRequest(
        host_name="pool-a",
        overlay_file=overlay_file(
            tmp_path, unit_roots=[str(units)], **_no_path(tmp_path)
        ),
        parents=(str(base),),
        class_budget_seconds=0,
    )

    assert reading._read_containers(_no_end()).not_read == unread
    result = handler.handle(request)

    assert _by_name(result)[kid.name].result == "not_seen"
    reason = _by_name(result)[kid.name].reason
    assert "containers" in reason.removeprefix("not_read:").split(",")


def test_an_inspection_that_hangs_after_one_mount_ends_in_time(
    tmp_path: Path, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    named = _folder(base, "named")
    lines = [_mounts_line(str(named))]
    script = _inspecting(tmp_path, lines, 'printf "[{"\nexec sleep 30')
    _docker(tmp_path, monkeypatch, script)
    started = time.monotonic()

    found = reading._read_containers(
        reading._Deadline(time.monotonic, time.monotonic() + 2)
    )

    assert time.monotonic() - started < 10
    assert found.paths == [str(named)]
    assert found.not_read == ["1 of 2 containers"]


def test_a_mount_above_through_an_alias_uses_the_folder(
    tmp_path: Path, base: Path
) -> None:
    _folder(base, "kid")
    alias = tmp_path.resolve() / "alias"
    alias.symlink_to(base)

    result = _read(tmp_path, (base,), ports=_ports(mounts={str(alias)}))

    assert _by_name(result)["kid"].result == "used"


# --- unit files ---------------------------------------------------------------------------------------------------


def _units(*roots: Path) -> Any:
    return reading._read_units(tuple(str(root) for root in roots), _no_end())


def _unit(folder: Path, name: str, text: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text)


def test_whole_unit_folders_are_complete(tmp_path: Path) -> None:
    _unit(tmp_path / "units", "a.service", "ExecStart=/opt/a\n")

    found = _units(tmp_path / "units", tmp_path / "absent")

    assert found.not_read == [f"unit folder {tmp_path / 'absent'} does not exist"]
    assert found.texts == ["ExecStart=/opt/a\n"]


def test_no_declared_unit_folder_is_not_complete() -> None:
    assert _units().not_read == ["no unit folder is declared"]


def test_an_unreadable_nested_unit_folder_is_not_complete(
    tmp_path: Path, locked: list[Path]
) -> None:
    root = tmp_path / "units"
    _unit(root, "a.service", "ExecStart=/opt/a\n")
    _unit(root / "a.service.d", "x.conf", "Environment=D=/opt/b\n")
    _close(root / "a.service.d", locked)

    found = _units(root)

    assert found.texts == ["ExecStart=/opt/a\n"]
    assert found.not_read == [f"unit folder {root / 'a.service.d'}"]


def test_an_unreadable_unit_file_is_not_complete(
    tmp_path: Path, locked: list[Path]
) -> None:
    root = tmp_path / "units"
    _unit(root, "a.service", "ExecStart=/opt/a\n")
    _close(root / "a.service", locked)

    assert _units(root).not_read == [f"unit file {root / 'a.service'}"]


def test_a_linked_drop_in_folder_is_read(tmp_path: Path) -> None:
    root = tmp_path / "units"
    root.mkdir()
    _unit(tmp_path / "elsewhere", "x.conf", "Environment=D=/opt/only\n")
    (root / "a.service.d").symlink_to(tmp_path / "elsewhere")

    found = _units(root)

    assert found.not_read == []
    assert found.texts == ["Environment=D=/opt/only\n"]


def test_a_home_specifier_is_not_complete(tmp_path: Path) -> None:
    root = tmp_path / "units"
    _unit(root, "a.service", "ExecStart=%h/bin/a\n")

    assert _units(root).not_read == [f"unit file {root / 'a.service'}: home specifier"]


# --- lanes and runners --------------------------------------------------------------------------------------------


def _row_of(path: str) -> Any:
    request = ModelHostRetentionSettingsRequest(overlay_file=path)
    return HandlerHostRetentionSettings().handle(request).overlay.hosts[0]


def _lane_row(tmp_path: Path, *, runs: Path, receipts: Path) -> Any:
    path = overlay_file(
        tmp_path,
        lane_run_roots=[str(runs)],
        receipt_roots=[str(receipts)],
        **_no_path(tmp_path),
    )
    return _row_of(path)


def _run_folder(runs: Path, lane: str, pid: str) -> Path:
    folder = runs / f"rlane-{lane}-abc123"
    folder.mkdir(parents=True)
    (folder / "run.pid").write_text(pid)
    return folder


def _lanes(tmp_path: Path) -> Any:
    # A declared root that does not exist is not read, so both declared here exist.
    for root in ("runs", "receipts"):
        (tmp_path / root).mkdir(exist_ok=True)
    row = _lane_row(tmp_path, runs=tmp_path / "runs", receipts=tmp_path / "receipts")
    return reading._read_lanes(row, _no_end())


def _receipt(tmp_path: Path, lane: str, text: str) -> Path:
    folder = tmp_path / "receipts" / lane
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "r.json"
    path.write_text(text)
    return path


def test_whole_lane_and_receipt_roots_are_complete(tmp_path: Path) -> None:
    _run_folder(tmp_path / "runs", "lane-q", str(os.getpid()))
    _receipt(tmp_path, "lane-r", '{"final": false}')
    _receipt(tmp_path, "lane-s", '{"final": true}')

    found = _lanes(tmp_path)

    assert found.not_read == []
    assert found.lanes == {"lane-q", "lane-r"}


def test_no_declared_lane_root_is_not_complete(tmp_path: Path) -> None:
    path = overlay_file(tmp_path, **_no_path(tmp_path))
    row = _row_of(path)

    assert reading._read_lanes(row, _no_end()).not_read == [
        "no lane or receipt root is declared"
    ]


@pytest.mark.parametrize("text", ["not a number", "-1"])
def test_a_process_id_file_that_says_nothing_is_not_complete(
    tmp_path: Path, text: str
) -> None:
    _run_folder(tmp_path / "runs", "lane-q", str(os.getpid()))
    bad = _run_folder(tmp_path / "runs", "lane-bad", text)

    found = _lanes(tmp_path)

    assert found.lanes == {"lane-q"}
    assert found.not_read == [f"process id file of {bad}"]


@pytest.mark.parametrize("text", ["{", "{}", '{"final": "false"}', "[]"])
def test_a_receipt_that_does_not_say_final_is_not_complete(
    tmp_path: Path, text: str
) -> None:
    _receipt(tmp_path, "lane-r", '{"final": false}')
    path = _receipt(tmp_path, "lane-bad", text)

    found = _lanes(tmp_path)

    assert found.lanes == {"lane-r"}
    assert found.not_read == [f"receipt {path}"]


def test_an_unlistable_lane_root_is_not_complete(
    tmp_path: Path, locked: list[Path]
) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    _close(runs, locked)

    assert _lanes(tmp_path).not_read == [f"folder {runs}"]


def test_a_runner_declared_through_a_link_uses_the_folder_under_given_parents(
    tmp_path: Path, base: Path
) -> None:
    _folder(base, "real")
    _folder(base, "other")
    alias = tmp_path.resolve() / "alias"
    alias.mkdir()
    (alias / "r1").symlink_to(base / "real")
    fields = {"runner_groups": [_runner_row(alias / "{id}", ["r1"])]}

    result = _read(tmp_path, (base,), host_fields=fields)

    assert result.status == "ok"
    assert _by_name(result)["real"].result == "used"
    assert _by_name(result)["other"].result == "unused"


# --- the mount table and the scope --------------------------------------------------------------------------------

_ROOT_MOUNT = "1 0 8:1 / / rw,relatime - ext4 /dev/x rw\n"


def _mounted_table(tmp_path: Path, text: str | None) -> str:
    proc = tmp_path / "mount-proc"
    (proc / "self").mkdir(parents=True)
    if text is not None:
        (proc / "self" / "mountinfo").write_text(text)
    return str(proc)


def _scopes(tmp_path: Path, base: Path, table: str | None) -> dict[str, str]:
    handler = reading.HandlerHostFolderRead(
        references=ProcessReferences,
        ports=_ports(),
        proc_root=_mounted_table(tmp_path, table),
    )
    result = handler.handle(
        ModelHostFolderReadRequest(
            host_name="pool-a",
            overlay_file=overlay_file(tmp_path, **_no_path(tmp_path)),
            parents=(str(base),),
            class_budget_seconds=0,
        )
    )
    return {os.path.basename(one.path): one.scope for one in result.folders}


def test_a_whole_mount_table_blocks_nothing(tmp_path: Path, base: Path) -> None:
    _folder(base, "a")

    assert _scopes(tmp_path, base, _ROOT_MOUNT) == {"a": "ok"}


@pytest.mark.parametrize(
    "table",
    [
        None,
        "",
        _ROOT_MOUNT + "2 1 8:2 / /mnt rw\n",
        _ROOT_MOUNT + "2 1 8:2 / /mnt rw -",
    ],
    ids=["missing", "empty", "cut-after-six-fields", "half-line"],
)
def test_a_mount_table_not_read_whole_is_incomplete_unless_something_blocks(
    tmp_path: Path, base: Path, table: str | None
) -> None:
    _folder(base, "a")
    _folder(base, "blocked/.ssh")

    assert _scopes(tmp_path, base, table) == {"a": "incomplete", "blocked": "blocked"}


@pytest.mark.parametrize(
    "line",
    [
        "2 1 8:1 {kid}/below /mnt/else rw - ext4 /dev/x rw\n",
        "2 1 8:1 {kid} /mnt/else rw - ext4 /dev/x rw\n",
        "2 1 8:1 {base} /mnt/else rw - ext4 /dev/x rw\n",
        "2 1 8:1 /other {kid}/inner rw - ext4 /dev/x rw\n",
    ],
    ids=["shows-a-part", "shows-it", "shows-above", "same-device-bind-inside"],
)
def test_a_mount_that_shows_or_enters_a_folder_blocks_it(
    tmp_path: Path, base: Path, line: str
) -> None:
    kid = _folder(base, "kid")
    _folder(kid, "inner")
    _folder(kid, "below")
    _folder(base, "other")
    table = _ROOT_MOUNT + line.format(kid=kid, base=base) + "junk\n"

    found = _scopes(tmp_path, base, table)

    assert found["kid"] == "blocked"
    assert found["other"] == ("blocked" if "{base}" in line else "incomplete")


@pytest.mark.parametrize(
    "build",
    [
        lambda f: _folder(f, "sub/.ssh"),
        lambda f: (f / "server.pem").write_text("x"),
        lambda f: _folder(f, "sub/.git"),
        lambda f: os.mkfifo(f / "pipe"),
        lambda f: _folder(f, "memory"),
    ],
    ids=["ssh", "pem", "nested-git", "pipe", "protected-leaf"],
)
def test_what_protects_a_folder_blocks_it(
    tmp_path: Path, base: Path, build: Any
) -> None:
    build(_folder(base, "f"))
    _folder(base, "other")

    assert _scopes(tmp_path, base, _ROOT_MOUNT) == {"f": "blocked", "other": "ok"}


def test_a_protected_folder_above_blocks(tmp_path: Path, base: Path) -> None:
    parent = _folder(base, ".ssh")
    _folder(parent, "kid")

    assert _scopes(tmp_path, parent, _ROOT_MOUNT) == {"kid": "blocked"}


def test_an_archive_target_that_does_not_exist_yet_blocks_what_holds_it(
    tmp_path: Path, base: Path
) -> None:
    kid = _folder(base, "kid")
    _folder(base, "other")
    store = {"cold_store": {**_no_path(tmp_path)["cold_store"]}}
    store["cold_store"]["archive_target"] = str(kid / "not-yet")

    result = _read(tmp_path, (base,), host_fields=store)

    assert _by_name(result)["kid"].scope == "blocked"
    assert _by_name(result)["other"].scope == "ok"


def test_an_archive_setting_that_cannot_be_read_is_incomplete(
    tmp_path: Path, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(host: str, policy: Any) -> str:
        raise reading.StoreSnapshotUnusableError("planted")

    monkeypatch.setattr(archive_port, "stored_archive_root", broken)
    monkeypatch.setenv(
        archive_port.load_file_policy().archive_root_env, str(tmp_path / "readable")
    )
    _folder(base, "a")

    assert _scopes(tmp_path, base, _ROOT_MOUNT) == {"a": "incomplete"}


def test_a_dangling_link_a_process_names_is_used_blocked_and_unsized(
    tmp_path: Path, base: Path
) -> None:
    (base / "named").symlink_to(base / "nowhere")
    (base / "quiet").symlink_to(base / "nowhere")
    refs = ProcessReferences(blobs=[str(base / "named")])

    found = _by_name(_read(tmp_path, (base,), refs=refs))

    assert (found["named"].result, found["named"].scope) == ("used", "blocked")
    assert (found["quiet"].result, found["quiet"].scope) == ("not_seen", "blocked")
    assert found["named"].bytes_apparent is None


# --- parents without a list, limits and sizes ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "path", ["relative/scratch", "/a/$UNSET_PLANTED/scratch", "/a/../scratch"]
)
def test_a_given_parent_that_is_no_whole_path_is_refused_by_name(
    tmp_path: Path, path: str
) -> None:
    result = _read(tmp_path, (path,))

    assert result.status == "refused"
    assert path in result.refusals[0]


@pytest.mark.parametrize("template", ["/a/{id}/{other}/work", "rel/{id}/work"])
def test_a_declared_template_that_cannot_be_expanded_is_refused_by_name(
    tmp_path: Path, base: Path, template: str
) -> None:
    fields = {"runner_groups": [_runner_row(Path(template), ["r1"])]}

    result = _read(tmp_path, (base,), host_fields=fields)

    assert result.status == "refused"
    assert result.folders == ()


def test_a_host_declared_twice_is_refused_for_any_asked_host(tmp_path: Path) -> None:
    path = Path(overlay_file(tmp_path, **_no_path(tmp_path)))
    text = path.read_text()
    head, hosts = text.split("hosts:", 1)
    path.write_text(head + "hosts:" + hosts.rstrip("\n") + "\n" + hosts.lstrip("\n"))

    result = reading.HandlerHostFolderRead(ports=_ports()).handle(
        ModelHostFolderReadRequest(
            host_name="pool-z", overlay_file=str(path), class_budget_seconds=0
        )
    )

    assert result.status == "refused"


def test_an_overlay_that_cannot_be_read_is_refused(tmp_path: Path) -> None:
    result = reading.HandlerHostFolderRead(ports=_ports()).handle(
        ModelHostFolderReadRequest(
            host_name="pool-a",
            overlay_file=str(tmp_path / "absent.yaml"),
            class_budget_seconds=0,
        )
    )

    assert result.status == "refused"


def test_a_part_of_the_path_swapped_for_a_link_is_never_listed(
    tmp_path: Path, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = _folder(base, "middle/parent")
    target = _folder(tmp_path.resolve(), "target/parent/secret").parents[1]
    real_open = os.open

    def swapping(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if path == "middle" and not parent.parent.is_symlink():
            parent.parent.rename(base / "moved")
            (base / "middle").symlink_to(target)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", swapping)

    result = _read(tmp_path, (parent,))

    assert [one.listing for one in result.parents] == ["incomplete"]
    assert result.folders == ()


def test_two_devices_with_one_inode_number_both_count() -> None:
    walk = reading._Walk()
    for device in (1, 2):
        walk.count(
            os.stat_result((0o100600, 7, device, 2, 0, 0, 5, 0, 0, 0), {"st_blocks": 8})
        )

    assert len(walk.links) == 2


def test_the_package_store_is_searched_only_outside_the_folder(
    tmp_path: Path, base: Path
) -> None:
    cache = _folder(base, "uv-cache", a=10)
    elsewhere = tmp_path.resolve() / "elsewhere"
    os.link(cache / "a", elsewhere)

    result = _read(
        tmp_path,
        (base,),
        host_fields={"uv_caches": [_uv_row(cache)]},
    )

    found = _by_name(result)["uv-cache"]
    assert (found.outside_linked_files, found.outside_links_in_package_store) == (1, 0)


def test_the_given_parent_of_a_declared_scratch_is_listed(
    tmp_path: Path, base: Path
) -> None:
    scratch = _folder(base, "a/scratch")

    result = _read(
        tmp_path, (base,), host_fields={"age_classes": [scratch_class(scratch)]}
    )

    assert _by_name(result)["a"].scope == "blocked", "it holds a declared parent"


def test_a_mount_point_inside_is_not_entered_so_the_folder_is_not_seen(
    tmp_path: Path, base: Path
) -> None:
    _folder(base, "kid/inner", f=10)
    table = f"{_ROOT_MOUNT}2 1 8:1 /other {base}/kid/inner rw - ext4 /dev/x rw\n"
    handler = reading.HandlerHostFolderRead(
        references=ProcessReferences,
        ports=_ports(),
        proc_root=_mounted_table(tmp_path, table),
    )
    result = handler.handle(
        ModelHostFolderReadRequest(
            host_name="pool-a",
            overlay_file=overlay_file(tmp_path, **_no_path(tmp_path)),
            parents=(str(base),),
            class_budget_seconds=0,
        )
    )

    found = _by_name(result)["kid"]
    assert (found.result, found.reason) == ("not_seen", "mount_inside")
    assert found.bytes_apparent is None


def test_what_is_kept_does_not_grow_with_the_files_walked(
    tmp_path: Path, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Many small files and many names that stay inside leave running sums; only an outside link is remembered."""
    folder = _folder(base, "kid/sub").parent
    for number in range(200):
        (folder / f"one-{number}").write_bytes(b"0123456789")
        (folder / "sub" / f"two-{number}").write_bytes(b"0123456789")
        os.link(folder / "sub" / f"two-{number}", folder / f"again-{number}")
    (folder / "shared").write_bytes(b"0123456789")
    os.link(folder / "shared", tmp_path.resolve() / "elsewhere")
    inodes = {os.lstat(path).st_ino: os.lstat(path) for path in folder.rglob("*")}
    inodes[folder.stat().st_ino] = folder.stat()
    outside = os.lstat(folder / "shared").st_ino

    kept: list[int] = []
    handed: list[int] = []
    real_inspect = reading.HandlerHostFolderRead._inspect
    real_count = reading.count_sizes

    def inspecting(self: Any, one: Any, *args: Any) -> None:
        real_inspect(self, one, *args)
        kept.append(
            sum(
                len(value)
                for value in vars(one.walk).values()
                if isinstance(value, dict | list | set)
            )
        )

    def counting(facts: Any, finished: bool) -> Any:
        handed.append(len(facts))
        return real_count(facts, finished)

    monkeypatch.setattr(reading.HandlerHostFolderRead, "_inspect", inspecting)
    monkeypatch.setattr(reading, "count_sizes", counting)

    found = _by_name(_read(tmp_path, (base,)))["kid"]

    assert found.bytes_apparent == 401 * 10
    assert found.bytes_would_come_back == 512 * sum(
        info.st_blocks for number, info in inodes.items() if number != outside
    )
    assert (found.outside_linked_files, found.scope) == (1, "blocked")
    # one sum per kind of entry (file, folder) and one record for the outside link
    assert kept == [3], kept
    assert handed == [3], handed
