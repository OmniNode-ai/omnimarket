# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The list-only read of host folders: what it lists, what it sizes, what it calls used, and that it writes nothing.

Every tree is built under a temporary folder; every host, path and number is fixture data. The new modules are imported
inside each check, so a check fails for the missing operation and for nothing else.
"""

from __future__ import annotations

import importlib
import inspect
import os
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    FakeArchive,
    FakeLanes,
    FakeMounts,
    FakePreCommitStore,
    FakeRunnerRemove,
    FakeSuperseded,
    FakeUnits,
    FakeUv,
    FakeUvArchive,
    make_ports,
    overlay_file,
    scratch_class,
)

pytestmark = pytest.mark.unit

_NODE = "omnimarket.nodes.node_host_retention_effect"
_HANDLER_MODULE = f"{_NODE}.handlers.handler_host_folder_read"
_MODEL_MODULE = f"{_NODE}.models.model_host_folder_read"
_CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_host_retention_effect/contract.yaml"
)


def _handler_class() -> Any:
    return importlib.import_module(_HANDLER_MODULE).HandlerHostFolderRead


def _request_class() -> Any:
    return importlib.import_module(_MODEL_MODULE).ModelHostFolderReadRequest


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
    """Folders a check closes to reading; reopened afterwards."""
    folders: list[Path] = []
    yield folders
    for folder in folders:
        folder.chmod(0o700)


def _folder(parent: Path, name: str, **files: int) -> Path:
    path = parent / name
    path.mkdir(parents=True)
    for file_name, size in files.items():
        (path / file_name).write_bytes(b"x" * size)
    return path


def _ports(
    *,
    mounts: set[str] | None = None,
    mounts_unreadable: bool = False,
    units: list[str] | None = None,
    units_unreadable: bool = False,
    lanes: set[str] | None = None,
    lanes_unreadable: bool = False,
) -> Any:
    seen = None if mounts_unreadable else (mounts or set())
    return make_ports(
        superseded=FakeSuperseded(mounts=seen),
        # The running containers' port sees less than the all-container one: a stopped container is not in it.
        mounts=FakeMounts(None if mounts_unreadable else set()),
        units=FakeUnits(None if units_unreadable else (units or [])),
        lanes=FakeLanes(None if lanes_unreadable else (lanes or set())),
    )


def _read(
    tmp_path: Path,
    parents: tuple[Path | str, ...],
    *,
    host_fields: dict[str, Any] | None = None,
    host_name: str = "pool-a",
    ports: Any = None,
    refs: Any = None,
    budget: float = 0,
    **handler_args: Any,
) -> Any:
    if "proc_root" not in handler_args:
        found = ProcessReferences() if refs is None else refs
        handler_args["references"] = lambda: None if found == "unreadable" else found
    handler = _handler_class()(ports=ports or _ports(), **handler_args)
    return handler.handle(
        _request_class()(
            host_name=host_name,
            overlay_file=overlay_file(tmp_path, **(host_fields or _no_path(tmp_path))),
            parents=tuple(str(p) for p in parents),
            class_budget_seconds=budget,
        )
    )


def _no_path(tmp_path: Path) -> dict[str, Any]:
    """A row must declare one class; a cold store with no target declares no path of the node's own."""
    source = {
        "name": "none",
        "glob": str(tmp_path / "nothing" / "*"),
        "min_age_days": 30,
    }
    return {"cold_store": {"sources": [source]}}


def _by_path(result: Any) -> dict[str, Any]:
    paths = [folder.path for folder in result.folders]
    assert len(paths) == len(set(paths)), "a folder is listed twice"
    return {folder.path: folder for folder in result.folders}


def _one(result: Any, path: Path) -> Any:
    return _by_path(result)[str(path)]


def _sizes_null(folder: Any) -> bool:
    return (
        folder.bytes_apparent is None
        and folder.bytes_would_come_back is None
        and folder.outside_linked_files is None
        and folder.outside_links_in_package_store is None
    )


def _blocks(*paths: Path) -> int:
    return sum(os.lstat(path).st_blocks * 512 for path in paths)


def _snapshot(root: Path) -> dict[str, tuple[Any, ...]]:
    """Every entry under ``root``: kind, mode, size, times, inode, links and content. Access times are left out."""
    seen: dict[str, tuple[Any, ...]] = {}
    for current, dirs, files in os.walk(root):
        for name in [".", *dirs, *files]:
            path = os.path.normpath(os.path.join(current, name))
            info = os.lstat(path)
            content: bytes | str = b""
            if stat.S_ISLNK(info.st_mode):
                content = os.readlink(path)
            elif stat.S_ISREG(info.st_mode):
                content = Path(path).read_bytes()
            seen[path] = (
                info.st_mode,
                info.st_size,
                info.st_mtime_ns,
                info.st_ctime_ns,
                info.st_ino,
                info.st_nlink,
                content,
            )
    return seen


class _Clock:
    """Stands still until a listing of the marked folder, then jumps far past any budget a check passes."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def jump_when_listed(self, monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
        marked = os.stat(folder)

        def wrap(real: Any) -> Any:
            def listing(target: Any = ".") -> Any:
                info = os.fstat(target) if isinstance(target, int) else os.stat(target)
                if (info.st_dev, info.st_ino) == (marked.st_dev, marked.st_ino):
                    self.now += 100_000.0
                return real(target)

            return listing

        monkeypatch.setattr(os, "scandir", wrap(os.scandir))
        monkeypatch.setattr(os, "listdir", wrap(os.listdir))


def _process(
    proc: Path,
    pid: int,
    *,
    parent_pid: int = 1,
    cwd: Path | str = "/",
    root: Path | str = "/",
    cmdline: tuple[str, ...] = ("worker",),
    environ: tuple[str, ...] = (),
    maps: tuple[Path, ...] = (),
    opened: tuple[Path, ...] = (),
) -> Path:
    entry = proc / str(pid)
    (entry / "fd").mkdir(parents=True)
    (entry / "cmdline").write_bytes("".join(f"{a}\0" for a in cmdline).encode())
    (entry / "environ").write_bytes("".join(f"{a}\0" for a in environ).encode())
    (entry / "cwd").symlink_to(cwd)
    (entry / "root").symlink_to(root)
    (entry / "maps").write_text(
        "".join(f"7f00-7f01 r--p 00000000 08:01 1 {path}\n" for path in maps)
    )
    for number, path in enumerate(opened, start=3):
        (entry / "fd" / str(number)).symlink_to(path)
    (entry / "stat").write_text(f"{pid} (worker) S {parent_pid} 1 1 0 -1 0\n")
    (entry / "status").write_text(f"Name:\tworker\nPid:\t{pid}\nPPid:\t{parent_pid}\n")
    (entry / "cgroup").write_text("0::/user.slice\n")
    return entry


def _proc_table(tmp_path: Path) -> Path:
    proc = tmp_path / "proc"
    proc.mkdir()
    (proc / "locks").write_text("")
    (proc / "self").symlink_to(str(os.getpid()))
    return proc


# --- the interface ------------------------------------------------------------------------------------------------


def test_the_contract_declares_the_read_operation_with_its_models() -> None:
    handlers = yaml.safe_load(_CONTRACT.read_text())["handler_routing"]["handlers"]
    (entry,) = [h for h in handlers if h["operation"] == "read"]

    assert entry["handler"] == {
        "name": "HandlerHostFolderRead",
        "module": _HANDLER_MODULE,
    }
    assert entry["input_model"] == f"{_MODEL_MODULE}.ModelHostFolderReadRequest"
    assert entry["output_model"] == f"{_MODEL_MODULE}.ModelHostFolderReadResult"
    assert not [h for h in handlers if "remove" in h["operation"]]
    _handler_class()()


def test_a_time_limit_is_always_passed_and_no_number_is_a_default() -> None:
    request = _request_class()

    with pytest.raises(ValidationError):
        request(host_name="pool-a")
    with pytest.raises(ValidationError):
        request(host_name="pool-a", class_budget_seconds=-1)
    numbers = [
        name
        for name, field in request.model_fields.items()
        if not field.is_required() and isinstance(field.default, int | float)
    ]
    assert numbers == []
    parameters = inspect.signature(_handler_class()).parameters.values()
    assert [p.name for p in parameters if isinstance(p.default, int | float)] == []


# --- which folders are listed -------------------------------------------------------------------------------------


def test_candidates_are_the_immediate_folders_and_links_only(
    tmp_path: Path, base: Path
) -> None:
    _folder(base, "a")
    _folder(base, "a/deeper")
    _folder(base, ".hidden")
    (base / "plain-file").write_text("x")
    (base / "to-dir").symlink_to(base / "a")
    (base / "to-file").symlink_to(base / "plain-file")
    (base / "dangling").symlink_to(base / "nowhere")

    result = _read(tmp_path, (base,))

    assert result.status == "ok"
    assert result.host == "pool-a"
    assert sorted(_by_path(result)) == sorted(
        str(base / n) for n in (".hidden", "a", "dangling", "to-dir", "to-file")
    )
    assert [(p.path, p.listing, p.reason) for p in result.parents] == [
        (str(base), "complete", "")
    ]
    assert {f.parent for f in result.folders} == {str(base)}
    assert {f.folder_class for f in result.folders} == {"unknown"}


def test_with_no_parents_they_are_derived_from_every_path_the_row_declares(
    tmp_path: Path, base: Path
) -> None:
    scratch = _folder(base, "a/scratch")
    second = _folder(base, "a/second-scratch")
    cache = _folder(base, "b/uv-cache")
    work = _folder(base, "c/r1/work")
    old = _folder(base, "d/pnpm")
    left_over = _folder(base, "a/left-over")
    fields = {
        "age_classes": [
            scratch_class(scratch),
            scratch_class(second, name="scratch-b"),
        ],
        "uv_caches": [_uv_row(cache)],
        "runner_groups": [_runner_row(base / "c" / "{id}" / "work", ["r1"])],
        "superseded_caches": [{"name": "old", "path": str(old)}],
    }

    result = _read(tmp_path, (), host_fields=fields)

    assert result.status == "ok"
    assert sorted(p.path for p in result.parents) == sorted(
        str(p) for p in (base / "a", base / "b", base / "c" / "r1", base / "d")
    )
    assert sorted(_by_path(result)) == sorted(
        str(p) for p in (scratch, second, left_over, cache, work, old)
    )


def _uv_row(path: Path) -> dict[str, Any]:
    return {"path": str(path), "uv_binary": "uv", "min_gib": 1, "timeout_seconds": 5}


def _runner_row(template: Path, ids: list[str]) -> dict[str, Any]:
    return {
        "ids": ids,
        "container_template": "ci-{id}",
        "container_user": "runner",
        "mounts": [
            {
                "host_root_template": str(template),
                "container_root": "actions-runner/_work",
                "disposable_patterns": ["*"],
                "keep_gib": 1,
            }
        ],
    }


def test_given_parents_are_listed_instead_of_the_derived_ones(
    tmp_path: Path, base: Path
) -> None:
    scratch = _folder(base, "a/scratch")
    named = _folder(base, "b/named")

    result = _read(
        tmp_path,
        (base / "b",),
        host_fields={"age_classes": [scratch_class(scratch)]},
    )

    assert [p.path for p in result.parents] == [str(base / "b")]
    assert list(_by_path(result)) == [str(named)]


def test_a_row_that_declares_no_path_says_so_and_is_no_empty_success(
    tmp_path: Path,
) -> None:
    result = _read(tmp_path, ())

    assert result.status == "no_parents_declared"
    assert result.parents == ()
    assert result.folders == ()


def test_a_host_with_no_row_says_so(tmp_path: Path, base: Path) -> None:
    scratch = _folder(base, "a/scratch")

    result = _read(
        tmp_path,
        (),
        host_name="pool-z",
        host_fields={"age_classes": [scratch_class(scratch)]},
    )

    assert result.status == "no_parents_declared"
    assert result.folders == ()


@pytest.mark.parametrize("below", [False, True], ids=["itself", "in-its-path"])
def test_a_parent_reached_through_a_link_is_not_listed(
    tmp_path: Path, base: Path, below: bool
) -> None:
    _folder(base, "real/inner/kid")
    (base / "alias").symlink_to(base / "real")
    parent = base / "alias" / "inner" if below else base / "alias"

    result = _read(tmp_path, (parent,))

    assert [(p.path, p.listing, p.reason) for p in result.parents] == [
        (str(parent), "incomplete", "parent_is_symlink")
    ]
    assert result.folders == ()


def test_a_link_is_blocked_unsized_and_not_seen_and_its_target_never_looked_at(
    tmp_path: Path, base: Path
) -> None:
    outside = _folder(tmp_path.resolve(), "outside", big=100_000)
    (base / "link").symlink_to(outside)
    (base / "dangling").symlink_to(base / "nowhere")

    result = _read(tmp_path, (base,))

    for name in ("link", "dangling"):
        folder = _one(result, base / name)
        assert (folder.result, folder.scope) == ("not_seen", "blocked")
        assert _sizes_null(folder)
        assert folder.signature is None


def test_a_link_whose_own_path_is_named_is_used(tmp_path: Path, base: Path) -> None:
    (base / "dangling").symlink_to(base / "nowhere")

    ports = _ports(units=[f"[Service]\nWorkingDirectory={base / 'dangling'}\n"])
    folder = _one(_read(tmp_path, (base,), ports=ports), base / "dangling")

    assert (folder.result, folder.scope) == ("used", "blocked")


def test_a_folder_that_holds_another_parent_is_blocked(
    tmp_path: Path, base: Path
) -> None:
    holder = _folder(base, "holder")
    _folder(holder, "inner/kid")
    plain = _folder(base, "plain")

    result = _read(tmp_path, (base, holder / "inner"))

    assert _one(result, holder).scope == "blocked"
    assert _one(result, plain).scope == "ok"


# --- used, unused and not seen ------------------------------------------------------------------------------------


def test_a_folder_nothing_names_is_unused_in_this_one_reading(
    tmp_path: Path, base: Path
) -> None:
    quiet = _folder(base, "quiet", f=10)

    result = _read(tmp_path, (base,))

    folder = _one(result, quiet)
    assert (folder.result, folder.scope) == ("unused", "ok")
    assert result.reading_scope == "single_reading"


@pytest.mark.parametrize("where", ["exact", "above", "inside"])
def test_a_stopped_container_mount_makes_it_used(
    tmp_path: Path, base: Path, where: str
) -> None:
    named = _folder(base, "named/inside")
    other = _folder(base, "other")
    source = {"exact": base / "named", "above": base, "inside": named}[where]

    result = _read(tmp_path, (base,), ports=_ports(mounts={str(source)}))

    assert _one(result, base / "named").result == "used"
    assert _one(result, other).result == ("used" if where == "above" else "unused")


@pytest.mark.parametrize("how", ["cwd", "environment", "command_line", "open_file"])
def test_a_process_that_names_it_makes_it_used(
    tmp_path: Path, base: Path, how: str
) -> None:
    named = _folder(base, "named", f=1)
    other = _folder(base, "other")
    refs = {
        "cwd": ProcessReferences(directories=[named], blobs=[str(named)]),
        "environment": ProcessReferences(blobs=[f"tool\nCACHE_DIR={named}"]),
        "command_line": ProcessReferences(
            blobs=[f"tool\n--root\n{named}"], commands=[f"tool --root {named}"]
        ),
        "open_file": ProcessReferences(blobs=[str(named / "f")]),
    }[how]

    result = _read(tmp_path, (base,), refs=refs)

    assert _one(result, named).result == "used"
    assert _one(result, other).result == "unused"


@pytest.mark.parametrize("how", ["root", "mapping", "environment"])
def test_the_process_table_is_read_for_roots_mappings_and_environment(
    tmp_path: Path, base: Path, how: str
) -> None:
    named = _folder(base, "named", f=1)
    other = _folder(base, "other")
    proc = _proc_table(tmp_path)
    _process(proc, os.getpid())
    choices: dict[str, dict[str, Any]] = {
        "root": {"root": named},
        "mapping": {"maps": (named / "f",)},
        "environment": {"environ": (f"DATA={named}",)},
    }
    _process(proc, os.getpid() + 5000, **choices[how])

    result = _read(tmp_path, (base,), proc_root=str(proc))

    assert _one(result, named).result == "used"
    assert _one(result, other).result == "unused"


def test_the_readers_own_process_tree_is_not_a_user(tmp_path: Path, base: Path) -> None:
    walked = _folder(base, "walked", f=1)
    proc = _proc_table(tmp_path)
    own = os.getpid()
    _process(proc, own, cwd=walked, opened=(walked / "f",), environ=(f"P={walked}",))
    _process(proc, own + 5000, parent_pid=own, cwd=walked, cmdline=("du", str(walked)))

    result = _read(tmp_path, (base,), proc_root=str(proc))

    assert _one(result, walked).result == "unused"


def test_a_unit_file_that_names_it_makes_it_used(tmp_path: Path, base: Path) -> None:
    named = _folder(base, "named")
    other = _folder(base, "other")
    ports = _ports(units=[f"[Service]\nExecStart={named}/bin/serve --port 1\n"])

    result = _read(tmp_path, (base,), ports=ports)

    assert _one(result, named).result == "used"
    assert _one(result, other).result == "unused"


def test_a_live_lane_that_names_it_makes_it_used(tmp_path: Path, base: Path) -> None:
    named = _folder(base, "rlane-lane-q-abc123")
    other = _folder(base, "other")

    result = _read(tmp_path, (base,), ports=_ports(lanes={"lane-q"}))

    assert _one(result, named).result == "used"
    assert _one(result, other).result == "unused"


def test_a_declared_runner_with_no_container_makes_it_used(
    tmp_path: Path, base: Path
) -> None:
    _folder(base, "r1/work")
    _folder(base, "r2/work")
    fields = {"runner_groups": [_runner_row(base / "{id}" / "work", ["r1"])]}

    result = _read(tmp_path, (base,), host_fields=fields)

    assert _one(result, base / "r1").result == "used"
    assert _one(result, base / "r2").result == "unused"


def test_a_name_that_only_starts_the_same_is_not_a_use(
    tmp_path: Path, base: Path
) -> None:
    short = _folder(base, "run")
    long = _folder(base, "run-2")

    result = _read(tmp_path, (base,), ports=_ports(mounts={str(long)}))

    assert _one(result, long).result == "used"
    assert _one(result, short).result == "unused"


def test_a_reference_through_a_link_is_resolved_to_the_folder(
    tmp_path: Path, base: Path
) -> None:
    named = _folder(base, "real")
    other = _folder(base, "other")
    alias = tmp_path.resolve() / "alias"
    alias.symlink_to(named)
    ports = _ports(units=[f"[Service]\nWorkingDirectory={alias}\n"])

    result = _read(tmp_path, (base,), ports=ports)

    assert _one(result, named).result == "used"
    assert _one(result, other).result == "unused"


def test_a_reference_that_cannot_be_resolved_gives_not_seen(
    tmp_path: Path, base: Path, locked: list[Path]
) -> None:
    quiet = _folder(base, "quiet")
    closed = _folder(tmp_path.resolve(), "closed")
    (closed / "alias").symlink_to(quiet)
    closed.chmod(0)
    locked.append(closed)

    ports = _ports(mounts={str(closed / "alias")})

    assert _one(_read(tmp_path, (base,), ports=ports), quiet).result == "not_seen"


@pytest.mark.parametrize(
    "broken", ["processes", "one_process", "mounts", "units", "lanes"]
)
def test_a_source_that_cannot_be_read_gives_not_seen_never_unused(
    tmp_path: Path, base: Path, broken: str
) -> None:
    quiet = _folder(base, "quiet", f=10)
    refs: Any = None
    if broken == "processes":
        refs = "unreadable"
    if broken == "one_process":
        refs = ProcessReferences(unreadable=[os.getpid() + 5000])
    ports = _ports(
        mounts_unreadable=broken == "mounts",
        units_unreadable=broken == "units",
        lanes_unreadable=broken == "lanes",
    )

    folder = _one(_read(tmp_path, (base,), ports=ports, refs=refs), quiet)

    assert folder.result == "not_seen"
    assert folder.bytes_apparent == 10


def test_a_proven_use_holds_when_another_source_cannot_be_read(
    tmp_path: Path, base: Path
) -> None:
    named = _folder(base, "named")
    ports = _ports(mounts={str(named)}, units_unreadable=True, lanes_unreadable=True)

    result = _read(tmp_path, (base,), ports=ports, refs="unreadable")

    assert _one(result, named).result == "used"


def test_a_walk_that_fails_is_not_seen_with_no_size(
    tmp_path: Path, base: Path, locked: list[Path]
) -> None:
    broken = _folder(base, "broken", f=10)
    closed = _folder(broken, "closed", g=10)
    closed.chmod(0)
    locked.append(closed)
    whole = _folder(base, "whole", f=10)

    result = _read(tmp_path, (base,))

    folder = _one(result, broken)
    assert (folder.result, folder.scope) == ("not_seen", "incomplete")
    assert _sizes_null(folder)
    assert _one(result, whole).result == "unused"


def test_a_parent_that_cannot_be_listed_is_incomplete_and_reports_no_child(
    tmp_path: Path, base: Path, locked: list[Path]
) -> None:
    parent = _folder(base, "parent")
    _folder(parent, "kid")
    parent.chmod(0)
    locked.append(parent)

    result = _read(tmp_path, (parent,))

    assert [p.listing for p in result.parents] == ["incomplete"]
    assert result.folders == ()


# --- the time limit -----------------------------------------------------------------------------------------------


def _three_folders(base: Path) -> tuple[list[Path], Path]:
    folders = [_folder(base, name, f=10) for name in ("a", "b", "c")]
    marked = _folder(folders[1], "one/two")
    _folder(marked, "three/four")
    return folders, marked


def _assert_nothing_guessed(
    result: Any, folders: list[Path], used: tuple[Path, ...] = ()
) -> None:
    """Every folder is read whole, or says it was not, or was never discovered under an incomplete parent."""
    listed = _by_path(result)
    listing = result.parents[0].listing
    for folder in folders:
        found = listed.get(str(folder))
        if found is None:
            assert listing == "incomplete", f"{folder.name} is silently missing"
        elif folder in used:
            assert found.result == "used"
        elif found.result == "unused":
            assert not _sizes_null(found), "unused where nothing was read"
        else:
            assert found.result == "not_seen"
            assert found.reason == "survey_cut_off"
            assert _sizes_null(found)


def test_a_walk_cut_off_by_the_time_limit_is_not_seen_with_no_size(
    tmp_path: Path, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folders, marked = _three_folders(base)
    clock = _Clock()
    clock.jump_when_listed(monkeypatch, marked)

    result = _read(tmp_path, (base,), budget=30, clock=clock)

    cut = _one(result, folders[1])
    assert (cut.result, cut.scope, cut.reason) == (
        "not_seen",
        "incomplete",
        "survey_cut_off",
    )
    assert _sizes_null(cut)
    _assert_nothing_guessed(result, folders)


def test_a_use_proven_before_the_cut_off_is_used_with_no_size(
    tmp_path: Path, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folders, marked = _three_folders(base)
    clock = _Clock()
    clock.jump_when_listed(monkeypatch, marked)
    ports = _ports(mounts={str(folders[1])})

    result = _read(tmp_path, (base,), budget=30, clock=clock, ports=ports)

    assert _one(result, folders[1]).result == "used"
    assert _sizes_null(_one(result, folders[1]))
    _assert_nothing_guessed(result, folders, used=(folders[1],))


def test_a_parent_whose_listing_stopped_guesses_nothing_about_its_children(
    tmp_path: Path, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folders, _ = _three_folders(base)
    clock = _Clock()
    clock.jump_when_listed(monkeypatch, base)

    result = _read(tmp_path, (base,), budget=30, clock=clock)

    assert "unused" not in {f.result for f in result.folders}
    _assert_nothing_guessed(result, folders)


def test_a_limit_of_zero_is_no_limit(
    tmp_path: Path, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folders, marked = _three_folders(base)
    clock = _Clock()
    clock.jump_when_listed(monkeypatch, marked)

    result = _read(tmp_path, (base,), budget=0, clock=clock)

    assert [p.listing for p in result.parents] == ["complete"]
    for folder in folders:
        assert _one(result, folder).result == "unused"
        assert not _sizes_null(_one(result, folder))


# --- sizes, identity and signature --------------------------------------------------------------------------------


def test_sizes_count_every_inode_once_and_never_a_link_target(
    tmp_path: Path, base: Path
) -> None:
    outside = _folder(tmp_path.resolve(), "far-" + "x" * 80, big=100_000)
    folder = _folder(base, "f", a=5000)
    sub = _folder(folder, "sub", b=7000)
    os.link(folder / "a", folder / "a-again")
    (folder / "link").symlink_to(outside / "big")

    found = _one(_read(tmp_path, (base,)), folder)

    assert found.bytes_apparent == 12_000
    assert found.bytes_would_come_back == _blocks(
        folder, folder / "a", sub, sub / "b", folder / "link"
    )


def test_apparent_bytes_are_file_sizes_and_come_back_bytes_are_blocks(
    tmp_path: Path, base: Path
) -> None:
    folder = _folder(base, "f")
    with (folder / "sparse").open("wb") as handle:
        handle.truncate(1_048_576)

    found = _one(_read(tmp_path, (base,)), folder)

    assert found.bytes_apparent == 1_048_576
    assert found.bytes_would_come_back == _blocks(folder, folder / "sparse")


def test_a_file_linked_outside_does_not_come_back_and_its_links_are_counted(
    tmp_path: Path, base: Path
) -> None:
    folder = _folder(base, "f", o=3000, p=2000, q=1000)
    cache = _folder(tmp_path.resolve(), "store/uv-cache")
    elsewhere = _folder(tmp_path.resolve(), "elsewhere")
    os.link(folder / "o", cache / "o1")
    os.link(folder / "o", elsewhere / "o2")
    os.link(folder / "p", folder / "p2")

    result = _read(tmp_path, (base,), host_fields={"uv_caches": [_uv_row(cache)]})

    found = _one(result, folder)
    assert found.bytes_apparent == 6000
    assert found.bytes_would_come_back == _blocks(folder, folder / "p", folder / "q")
    assert found.outside_linked_files == 1
    assert found.outside_links_in_package_store == 1
    assert found.result == "unused"


def test_identity_and_owner_are_those_of_the_entry_itself(
    tmp_path: Path, base: Path
) -> None:
    folder = _folder(base, "f")
    info = os.lstat(folder)

    found = _one(_read(tmp_path, (base,)), folder)

    assert (found.device, found.inode, found.owner_uid) == (
        info.st_dev,
        info.st_ino,
        info.st_uid,
    )


def test_the_signature_is_stable_survives_a_rename_and_moves_with_a_change(
    tmp_path: Path, base: Path
) -> None:
    folder = _folder(base, "f", a=10)
    first = _one(_read(tmp_path, (base,)), folder).signature
    again = _one(_read(tmp_path, (base,)), folder).signature
    folder = folder.rename(base / "renamed")
    renamed = _one(_read(tmp_path, (base,)), folder).signature
    os.utime(folder / "a", ns=(1_000_000_000, 1_000_000_000))
    changed = _one(_read(tmp_path, (base,)), folder)

    assert first
    assert first == again == renamed
    assert changed.signature != first
    assert changed.result == "unused", "a changed tree is not a use"


# --- nothing is written -------------------------------------------------------------------------------------------


def test_the_read_writes_renames_and_removes_nothing(
    tmp_path: Path, base: Path
) -> None:
    scratch = _folder(base, "a/scratch", f=10)
    cache = _folder(base, "a/uv-cache", g=10)
    _folder(base, "a/quiet", h=10)
    (base / "a" / "link").symlink_to(scratch)
    ports = _ports()
    superseded = ports.superseded
    remover, uv, archive = FakeRunnerRemove(), FakeUv(), FakeUvArchive()
    store, kept_copies = FakePreCommitStore(), FakeArchive(tmp_path / "archive")
    ports = make_ports(
        superseded=superseded,
        units=ports.unit_files,
        lanes=ports.lane_liveness,
        runner_remove=remover,
        uv=uv,
        uv_archive=archive,
        pre_commit=store,
        archive=kept_copies,
    )
    fields = {
        "age_classes": [scratch_class(scratch)],
        "uv_caches": [_uv_row(cache)],
    }
    overlay_file(tmp_path, **fields)
    before = _snapshot(tmp_path)

    result = _read(tmp_path, (), host_fields=fields, ports=ports)

    # The check's own helper writes the overlay again for the request; nothing else may differ.
    after = _snapshot(tmp_path)
    ignored = {str(tmp_path / "overlay.yaml")}
    assert {k: v for k, v in after.items() if k not in ignored} == {
        k: v for k, v in before.items() if k not in ignored
    }
    assert len(result.folders) == 4
    assert (remover.calls, remover.requests, uv.prunes) == ([], [], [])
    assert (archive.removed, store.calls, kept_copies.archived) == ([], [], [])
    assert superseded.emptied == []
