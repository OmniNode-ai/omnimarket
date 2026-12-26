# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the window of /update asks of the update (OMN-26620 AC231 to AC234 and AC237).

The real uv, a package index on this computer and tiny packages, as in the tests of the update
itself. The handler is asked directly, as the onex TUI asks it.

Failure modes, listed before the code:
  V1  the new onex takes its place before the person has said so, or after they took it back.
  V2  it takes its place while a task runs with the installed files.
  V3  an update that waits for the word cannot be stopped, or leaves its folder behind.
  V4  what is loaded already is not known, so a long load is promised that is none; or a
      damaged file counts as loaded, and "already loaded" is not true.
  V5  the speed of the last load is lost, or keeping it wipes the time of the last look; a
      record that cannot be read ends the update.
  V6  the bar goes back, says 100 before the end, or the time left forgets the last steps.
  V7  an onex that pip, pipx or uv pip installed, or a developer copy, is told the wrong
      command, or is changed.
  V8  loading ahead takes the whole connection, or changes the installed onex.
  V10 files of a version that nobody wants any more take the room of the new ones, or an
      update takes away what another installation of the same version loads.
  V11 too little room is seen only when the disk is full.
  V12 files are named although uv has to choose them, and an added package is lost, or
      parts are loaded that do not run on this computer.
  V13 the second onex is made file by file where the disk could clone it; or while that
      takes long, the time stands still and nobody can stop it.
  V14 the person waits until every file of the old onex is deleted; or these files stay.
  V15 what stops the update is said only when everything has been loaded: a folder that
      cannot be written, a launcher of another program, another installation that runs, sudo.
  V16 everything is loaded, and this same update runs in another window at that moment: the
      second one says that another installation runs, although it only has to wait.
  V17 a Mac needs ten seconds and more for the first start of the new onex, and the time
      stands still meanwhile.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from omnimarket.handlers import exact_environment
from omnimarket.handlers.update_record import keep, kept
from omnimarket.models.onex_update import (
    EnumOnexUpdateStatus,
    ModelOnexUpdateRequest,
    ModelOnexUpdateStep,
)
from omnimarket.nodes.node_onex_update_effect.handlers import handler_onex_update
from omnimarket.nodes.node_onex_update_effect.handlers.handler_onex_update import (
    PYTHON,
    HandlerOnexUpdate,
    OnexUpdateRefusedError,
)
from omnimarket.nodes.node_onex_update_effect.models.model_onex_update import (
    ModelOnexUpdatePlan,
)
from tests.e2e.test_onex_update_exact_parts_omn26620_a34 import (
    _CHANGED,
    _LARGE,
    _publish,
    machine,
)
from tests.e2e.test_onex_update_keeps_onex_omn26620_e2e import (
    NEW,
    OLD,
    Machine,
    _python,
    _until,
)

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(300)]

__all__ = ["machine", "pytestmark"]


class Window:
    """What the window of the onex TUI does with the update."""

    def __init__(self, machine: Machine) -> None:
        self.machine = machine
        self.updater = HandlerOnexUpdate(tool_env=machine.live, home=machine.home)
        self.request = ModelOnexUpdateRequest(index_url=f"{machine.index.url}/pypi")
        self.steps: list[ModelOnexUpdateStep] = []
        self.stop, self.go = threading.Event(), threading.Event()
        self.failed: OnexUpdateRefusedError | None = None
        self._thread: threading.Thread | None = None

    def look(self) -> ModelOnexUpdatePlan:
        return self.updater.plan(self.request)

    def start(self) -> None:
        plan = self.look()

        def run() -> None:
            try:
                self.updater.apply(
                    self.request, plan, self.steps.append, self.stop, self.go
                )
            except OnexUpdateRefusedError as error:
                self.failed = error

        self._thread = threading.Thread(target=run)
        self._thread.start()

    @property
    def ready(self) -> bool:
        return any(step.ready for step in self.steps)

    def ended(self, seconds: float = 60) -> bool:
        assert self._thread is not None
        self._thread.join(seconds)
        return not self._thread.is_alive()


@pytest.fixture
def window(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> Iterator[Window]:
    machine.env.pop("UV_DEFAULT_INDEX", None)
    for name, value in machine.env.items():
        monkeypatch.setenv(name, value)
    _publish(machine.index, NEW)
    machine.index.asked.clear()
    machine.index.sent.clear()
    made = Window(machine)
    yield made
    made.stop.set()
    made.go.set()
    if made.steps:
        assert made.ended(), "the update goes on for ever"


def _task(live: Path) -> int:
    """A task that runs with the files in live, as onex holds them for it."""
    folder = os.open(live, os.O_RDONLY)
    fcntl.flock(folder, fcntl.LOCK_SH)
    return folder


def _stays(condition: Callable[[], bool], seconds: float = 1.5) -> bool:
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if not condition():
            return False
        time.sleep(0.1)
    return True


def _refused(window: Window) -> str:
    """What the update says when it ends before a part of the new onex is asked for."""
    window.start()
    assert window.ended()
    assert window.failed is not None
    assert not [one for one in window.machine.index.asked if _CHANGED in one]
    return window.failed.message


def test_ac233_the_new_onex_waits_for_the_word(window: Window) -> None:
    """V1."""
    window.start()
    assert _until(lambda: window.ready, 60)
    assert _stays(lambda: window.machine.onex() == f"onex {OLD}")
    window.go.set()
    assert window.ended()
    assert window.failed is None
    assert window.machine.onex() == f"onex {NEW}"
    assert window.machine.leftovers() == []


def test_ac233_nobody_waits_until_the_old_onex_is_deleted(
    window: Window, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """V14."""
    begun, go_on = tmp_path / "begun", tmp_path / "go-on"
    slowly = f': > "{begun}"; while [ ! -e "{go_on}" ]; do sleep 0.05; done'
    monkeypatch.setattr(
        handler_onex_update, "_DELETE", f'({slowly}; /bin/rm -rf -- "$1") &'
    )
    window.start()
    window.go.set()
    try:
        assert window.ended()
        assert window.failed is None
        assert window.machine.onex() == f"onex {NEW}"
        assert _until(begun.exists, 20)
        [old] = window.machine.beside()
        window.updater.remove_leftovers()
        assert window.machine.beside() == [], f"{old} would stay after a shutdown"
    finally:
        go_on.touch()


def test_ac233_a_task_that_runs_keeps_its_files(window: Window) -> None:
    """V1, V2: the word is given while a task runs, taken back, and given again."""
    task = _task(window.machine.live)
    assert window.updater.task_runs()
    window.start()
    assert _until(lambda: window.ready, 60)
    window.go.set()
    assert _stays(lambda: window.machine.onex() == f"onex {OLD}")
    window.go.clear()
    time.sleep(1)  # the update has seen it
    os.close(task)
    assert not window.updater.task_runs()
    assert _stays(lambda: window.machine.onex() == f"onex {OLD}")
    window.go.set()
    assert window.ended()
    assert window.machine.onex() == f"onex {NEW}"


def test_ac235_tab_knows_the_commands_of_the_new_onex(window: Window) -> None:
    """V9: the installer added it for one shell; a file that nobody added is not made."""
    kept = window.machine.home / ".onex" / "completion.zsh"
    kept.parent.mkdir(exist_ok=True)
    kept.write_text("of the old onex\n")
    window.go.set()
    window.start()
    assert window.ended()
    assert window.failed is None
    assert kept.read_text() == f"onex {NEW}\n"
    assert not (kept.parent / "completion.bash").exists()


def test_ac232_an_update_that_waits_can_be_stopped(window: Window) -> None:
    """V3, V4: what was loaded is kept, and the next look knows it."""
    window.start()
    assert _until(lambda: window.ready, 60)
    window.stop.set()
    assert window.ended(10)
    assert window.failed is not None
    assert f"onex {OLD} is still installed" in window.failed.message
    assert window.machine.onex() == f"onex {OLD}"
    assert window.machine.leftovers() == []
    plan = window.look()
    assert plan.exact
    assert plan.here == plan.exact.size


@pytest.mark.parametrize("damage", ["none", "half", "wrong bytes"])
def test_ac230_the_plan_says_what_is_loaded_already(
    window: Window, damage: str
) -> None:
    """V4."""
    plan = window.look()
    assert (plan.status, plan.here) == (EnumOnexUpdateStatus.UPDATE, 0)
    assert plan.released
    assert plan.released.isoformat() == "2026-12-25T08:00:00+00:00"
    window.updater.load_ahead(plan, window.stop)
    plan = window.look()
    assert plan.exact
    assert plan.here == plan.exact.size
    large = window.updater.parts_folder / _CHANGED
    if damage == "half":
        large.rename(half := large.with_name(f"{large.name}.part"))
        os.truncate(half, 1_000_000)
        assert window.look().here == plan.exact.size - large_size(plan) + 1_000_000
    elif damage == "wrong bytes":
        large.write_bytes(b"x" * large.stat().st_size)
        assert window.look().here == plan.exact.size - large_size(plan)


def large_size(plan: ModelOnexUpdatePlan) -> int:
    assert plan.exact
    return next(part.size for part in plan.exact.missing if part.file == _CHANGED)


def test_ac234_loading_ahead_is_slow_and_changes_nothing(
    window: Window, monkeypatch: pytest.MonkeyPatch
) -> None:
    """V8: two megabytes at one megabyte a second."""
    monkeypatch.setattr(handler_onex_update, "_QUIET_SPEED", 1_000_000)
    plan = window.look()
    began = time.monotonic()
    window.updater.load_ahead(plan, window.stop)
    assert time.monotonic() - began > _LARGE / 1_000_000 * 0.8
    assert window.machine.onex() == f"onex {OLD}"
    assert window.machine.leftovers() == []


def test_ac236_what_an_older_version_left_makes_room(
    window: Window, monkeypatch: pytest.MonkeyPatch
) -> None:
    """V10: the disk is full until the old file is gone."""
    plan = window.look()
    assert plan.exact
    old = window.updater.parts_folder / "omnimarket-0.0.1-py3-none-any.whl"
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_bytes(bytes(1_000_000))
    disk = shutil.disk_usage(old.parent)
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda _: disk._replace(free=0 if old.exists() else disk.free),
    )
    window.updater.load_ahead(plan)
    assert (old.parent / _CHANGED).exists()


def test_ac236_too_little_room_is_said_before_a_part_is_loaded(
    window: Window, monkeypatch: pytest.MonkeyPatch
) -> None:
    """V11: two megabytes to load, twice as many when they are unpacked, and 20 MB for the
    rest."""
    disk = shutil.disk_usage(window.machine.home)
    monkeypatch.setattr(shutil, "disk_usage", lambda _: disk._replace(free=7_654_321))
    said = _refused(window)
    assert "There is not enough room on the disk." in said
    assert "The update needs 26 MB, and 7.7 MB are free." in said
    assert f"Nothing was changed: onex {OLD} still works" in said
    assert window.machine.onex() == f"onex {OLD}"


@pytest.mark.parametrize("which", ["tools", "omninode-onex", "bin", ".onex", ".lock"])
def test_ac236_a_folder_that_cannot_be_written_is_said_before_a_part_is_loaded(
    window: Window, which: str
) -> None:
    """V15."""
    if os.geteuid() == 0:
        pytest.skip("root may write everywhere")
    machine = window.machine
    place = {
        "tools": machine.live.parent,
        "omninode-onex": machine.live,
        "bin": machine.launchers,
        ".onex": machine.home / ".onex",
        ".lock": machine.live.parent / ".lock",
    }[which]
    if which == ".lock":
        place.touch()
    else:
        place.mkdir(exist_ok=True)
    if which == "bin":  # only a command that has no launcher needs that folder
        (place / "onex").unlink()
    mode = place.stat().st_mode
    place.chmod(0o500)
    try:
        said = _refused(window)
    finally:
        place.chmod(mode)
    named = re.search(r"write to (\S+?)[,.] ", said)
    assert named, said
    assert which in Path(named[1]).parts, said
    assert f"onex {OLD} stays" in said or f"onex {OLD} still works" in said


def test_ac236_a_launcher_of_another_program_is_said_before_a_part_is_loaded(
    window: Window,
) -> None:
    """V15."""
    taken = window.machine.launchers / "onex"
    taken.unlink()
    taken.write_text("#!/bin/sh\necho another program\n")
    assert f"{taken} belongs to another program" in _refused(window)
    assert "another program" in taken.read_text()


def test_ac229_with_nothing_left_to_load_another_installation_is_waited_for(
    window: Window,
) -> None:
    """V16."""
    window.updater.load_ahead(window.look())
    with (window.machine.live.parent / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        window.go.set()
        window.start()
        assert not window.ended(4), window.failed
    assert window.ended()
    assert window.failed is None
    assert window.machine.onex() == f"onex {NEW}"


def test_ac236_another_installation_is_said_before_a_part_is_loaded(
    window: Window,
) -> None:
    """V15: at once, and not after a minute in which it might have ended."""
    with (window.machine.live.parent / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        began = time.monotonic()
        said = _refused(window)
        assert time.monotonic() - began < 30
    assert "Another installation is running on this computer" in said
    assert f"onex {OLD} stays" in said


@pytest.mark.parametrize("who", ["sudo", "root in a container", "root and its onex"])
def test_ac236_sudo_is_said_before_a_part_is_loaded(
    window: Window, monkeypatch: pytest.MonkeyPatch, who: str
) -> None:
    """V15: with sudo the files would belong to root, and the next update could not change
    them. Root itself may update: in a container, and its own onex after ``sudo -i``."""
    if who != "root in a container":
        monkeypatch.setenv("SUDO_USER", "someone")
    if who != "root and its onex":  # there the files belong to whoever runs the update
        monkeypatch.setattr(
            os, "geteuid", lambda: window.machine.live.stat().st_uid + 1
        )
    if who == "sudo":
        with pytest.raises(OnexUpdateRefusedError, match="without sudo"):
            window.updater.load_ahead(window.look())
        said = _refused(window)
        assert "without sudo" in said
        assert f"onex {OLD} still works" in said
    else:
        window.go.set()
        window.start()
        assert window.ended()
        assert window.failed is None
        assert window.machine.onex() == f"onex {NEW}"


@pytest.mark.parametrize(
    "why",
    [
        "no list",
        "another system",
        "too old a system",
        "another Python",
        "added",
        "own index",
    ],
)
def test_ac237_where_the_list_cannot_be_used_no_files_are_named(
    window: Window, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    """V12: each reason alone, for any of them hides the others."""
    assert window.look().exact is not None
    machine, own = window.machine, f"{window.machine.index.url}/simple"
    if why == "added":
        machine.index.add("added-part", "3.0", {"added_part.py": ""})
        machine.uv("tool", "uninstall", "omninode-onex")
        machine.env["UV_DEFAULT_INDEX"] = own
        machine.install(_python(PYTHON), "--with", "added-part")
    elif why == "own index":
        monkeypatch.setenv("UV_DEFAULT_INDEX", own)
    elif why == "too old a system":
        _publish(machine.index, NEW, oldest="999.0")
    elif why == "another Python":
        _publish(machine.index, NEW, python="3.99")
    else:
        _publish(machine.index, NEW, listed="" if why == "no list" else why)
    plan = window.look()
    assert (plan.status, plan.exact) == (EnumOnexUpdateStatus.UPDATE, None)


def test_ac229_what_a_repair_of_the_same_version_loads_stays(window: Window) -> None:
    """V10: it takes also the parts that do not differ."""
    plan = window.look()
    assert plan.exact
    [same] = set(plan.exact.parts) - set(plan.exact.missing)
    there = window.updater.parts_folder / same.file
    there.parent.mkdir(parents=True, exist_ok=True)
    there.touch()
    window.updater.load_ahead(plan)
    assert there.exists()


def test_ac231_the_speed_of_a_load_tells_how_long_the_next_takes(
    window: Window,
) -> None:
    """V5: before the first load no time is claimed."""
    keep(window.machine.home / ".onex", checked_at=17.0)
    window.machine.index.rate = 1_000_000
    assert window.look().takes is None
    window.updater.load_ahead(window.look(), window.stop)
    assert "speed" not in kept(window.machine.home / ".onex"), (
        "a slow load ahead is no measure"
    )
    _forget(window)
    window.start()
    assert _until(lambda: window.ready, 60)
    window.stop.set()
    assert window.ended(10)
    told = kept(window.machine.home / ".onex")
    assert told["checked_at"] == 17.0
    speed = told["speed"]
    assert isinstance(speed, float)
    assert 300_000 < speed < 1_300_000
    assert window.look().takes == handler_onex_update._FINISH_SECONDS
    _forget(window)
    plan = window.look()
    assert plan.exact
    assert plan.takes is not None
    last_steps = handler_onex_update._FINISH_SECONDS
    assert plan.takes == pytest.approx(plan.exact.size / speed + last_steps, rel=0.01)


def _slow_links(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """Each file of the second onex takes a moment, as on a Mac whose disk cannot clone."""
    began, link = threading.Event(), exact_environment._link

    def slow(source: str, target: str) -> None:
        began.set()
        time.sleep(0.2)
        link(source, target)

    monkeypatch.setattr(exact_environment, "_clone", lambda *_: False, raising=False)
    monkeypatch.setattr(exact_environment, "_link", slow)
    return began


def test_ac231_the_time_goes_on_while_the_second_onex_is_made(
    window: Window, monkeypatch: pytest.MonkeyPatch
) -> None:
    """V13."""
    _slow_links(monkeypatch)
    window.go.set()
    window.start()
    assert window.ended()
    assert window.failed is None
    said = [step.seconds for step in window.steps if step.percent == 95]
    assert len(said) > 2, said


def test_ac231_the_time_goes_on_while_the_new_onex_is_checked(
    window: Window, monkeypatch: pytest.MonkeyPatch
) -> None:
    """V17."""
    slowly = "import time; time.sleep(4)\n" + handler_onex_update.COMMAND_LOAD_PROBE
    monkeypatch.setattr(handler_onex_update, "COMMAND_LOAD_PROBE", slowly)
    window.go.set()
    window.start()
    assert window.ended()
    assert window.failed is None
    said = [step.seconds for step in window.steps if step.percent == 97]
    assert len(said) > 2, said


def test_ac232_making_the_second_onex_can_be_stopped(
    window: Window, monkeypatch: pytest.MonkeyPatch
) -> None:
    """V13."""
    began = _slow_links(monkeypatch)
    window.start()
    assert began.wait(60)
    window.stop.set()
    assert window.ended(3), "it goes on although it was stopped"
    assert window.failed is not None
    assert window.machine.onex() == f"onex {OLD}"
    assert window.machine.leftovers() == []


def test_ac230_a_disk_that_clones_makes_the_second_onex_in_one_step(
    window: Window, monkeypatch: pytest.MonkeyPatch
) -> None:
    """V13: a copy stands in for the clone, which only the disk of a Mac can make. What
    Python has compiled for a single module does not come along: it may be of an older one."""
    packages = Path("lib") / f"python{PYTHON}" / "site-packages"
    old = window.machine.live / packages / "__pycache__" / "module.pyc"
    old.parent.mkdir(exist_ok=True)
    old.write_bytes(b"of an older one")

    def clone(live: Path, new: Path) -> bool:
        shutil.copytree(live, new, symlinks=True)
        return True

    linked: list[str] = []
    monkeypatch.setattr(exact_environment, "_clone", clone, raising=False)
    monkeypatch.setattr(
        exact_environment, "_link", lambda source, _target: linked.append(source)
    )
    window.go.set()
    window.start()
    assert window.ended()
    assert (window.failed, linked) == (None, [])
    assert not old.exists()
    assert window.machine.onex() == f"onex {NEW}"


def test_ac230_a_disk_that_cannot_clone_says_so_and_leaves_nothing(
    tmp_path: Path,
) -> None:
    """V13: on a Mac the copy is a second one; elsewhere there is none."""
    live, new = tmp_path / "live", tmp_path / "new"
    live.mkdir()
    (live / "file").write_text("old", encoding="utf-8")
    if exact_environment._clone(live, new):
        (new / "file").write_text("new", encoding="utf-8")
    else:
        assert not new.exists()
    assert (live / "file").read_text(encoding="utf-8") == "old"


def _forget(window: Window) -> None:
    for part in window.updater.parts_folder.iterdir():
        part.unlink()


@pytest.mark.parametrize("text", ["", "not json", "[1]", '{"speed": "fast"}'])
def test_ac231_a_record_that_cannot_be_read_claims_nothing(
    window: Window, text: str
) -> None:
    """V5."""
    record = window.machine.home / ".onex" / "update_check.json"
    record.parent.mkdir(exist_ok=True)
    record.write_text(text)
    assert window.look().takes is None
    keep(window.machine.home / ".onex", speed=5.0)
    assert kept(window.machine.home / ".onex")["speed"] == 5.0


def test_ac231_the_bar_only_goes_on(window: Window) -> None:
    """V6."""
    window.machine.index.rate = 1_000_000
    window.go.set()
    window.start()
    assert window.ended()
    percents = [step.percent for step in window.steps]
    assert percents == sorted(percents)
    assert percents[-1] == 100
    assert percents.count(100) == 1
    assert [step.phase for step in window.steps] == sorted(
        step.phase for step in window.steps
    )
    assert {step.phase for step in window.steps[:-1]} >= {0, 1, 2}
    loading = [step for step in window.steps if step.everything]
    assert loading[-1].there == loading[-1].everything
    known = [step for step in loading if step.left is not None]
    assert known, "the time left is never said"
    assert min(step.left or 0 for step in known) >= handler_onex_update._FINISH_SECONDS


def _env(folder: Path, installer: str, *, editable: bool = False) -> Path:
    """An environment with an onex that uv's tools did not install."""
    packages = folder / "lib/python3.12/site-packages"
    info = packages / f"omninode_onex-{OLD}.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(f"Name: omninode-onex\nVersion: {OLD}\n")
    (info / "INSTALLER").write_text(f"{installer}\n")
    if editable:
        (info / "direct_url.json").write_text(
            json.dumps({"url": "file:///work/onex", "dir_info": {"editable": True}})
        )
    (folder / "bin").mkdir()
    return folder


@pytest.mark.parametrize("way", ["pipx", "pip", "another pip", "uv pip", "a copy"])
def test_ac237_another_way_to_install_is_named_with_its_command(
    window: Window, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    """V7."""
    env = _env(
        tmp_path / "other", "uv" if way == "uv pip" else "pip", editable=way == "a copy"
    )
    if way == "pipx":
        (env / "pipx_metadata.json").write_text("{}")
    if "pip" in way:
        (env / "bin/pip").write_text("#!/bin/sh\n")
        (env / "bin/pip").chmod(0o755)
    if way == "pip":
        monkeypatch.setenv("PATH", f"{env}/bin:{os.environ['PATH']}")
    before = sorted(env.rglob("*"))
    updater = HandlerOnexUpdate(tool_env=env, home=window.machine.home)
    with pytest.raises(OnexUpdateRefusedError) as refused:
        updater.plan(window.request)
    assert (
        refused.value.command
        == {
            "pipx": "pipx upgrade omninode-onex",
            "pip": "pip install --upgrade omninode-onex",
            "another pip": f"{env}/bin/python -m pip install --upgrade omninode-onex",
            "uv pip": f"uv pip install --python {env} --upgrade omninode-onex",
            "a copy": "",
        }[way]
    )
    assert refused.value.command in refused.value.message
    assert ("/work/onex" in refused.value.message) is (way == "a copy")
    assert sorted(env.rglob("*")) == before
