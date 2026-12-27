# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An update never takes away the onex that works (OMN-26620 AC228).

The real ``onex update`` with the real uv, a package index on this computer that can be
slow, and tiny packages. On 2026-12-24 an update asked for Python 3.12 while the installed
onex ran on 3.13: uv removed the old onex, then downloaded for minutes, and the person who
stopped it had no onex left.

Failure modes, listed before the code:
  F1  another Python is asked for, and the working onex is removed before the new one is there.
  F2  the update is stopped, killed or loses its connection, and no onex is left, or nothing
      says which one is installed.
  F3  the new version cannot start, and the old one is replaced all the same.
  F5  a long wait is not explained.
  F7  the preparation leaves a folder or a second onex behind, or uv no longer knows onex.
  F10 packages that a person added are lost on the way.
  F11 the scripts or uv's record of the new onex name the folder it was prepared in.
  F12 a command that the new version no longer has keeps its launcher, or a new one gets none,
      or takes the place of another program's file.
  F13 two installations change the same files at the same time.
  F14 the folder cannot be written, and the person gets Python's words for it.
  F19 the folder of the commands cannot be written: the new onex takes the place, one of its
      commands has no launcher, and the message says that the old onex stays.
  F20 the update is ended from outside, and its download goes on behind it. Or one that was
      started with nohup ends with its terminal.
  F21 a killed update left the old onex, and nothing removes it until the next release.
  F22 what another update that still runs has prepared is taken for a leftover.
  F25 the question waited while another update has finished, and the message names the version
      that was there before it.
  F26 the last step fails when the old onex is gone already, and the message says that it stays.
"""

from __future__ import annotations

import fcntl
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import tomllib
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path

import pytest

from omnimarket.models.onex_update import ModelOnexUpdateRequest
from omnimarket.nodes.node_onex_update_effect.handlers.handler_onex_update import (
    INSTALL_LINE,
    PYTHON,
    HandlerOnexUpdate,
    OnexUpdateRefusedError,
)
from tests.e2e.slow_package_index import PackageIndex

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(300)]

OLD, NEW = "0.0.8", "0.0.9"
#: A megabyte takes four seconds: a test has time to stop a download in the middle.
SLOW = 250_000
_LARGE = 2_000_000

#: What ``onex update`` needs of the new onex: a command line that can be loaded. The
#: installer also asks the installed one which of two versions is newer.
_PARTS = {
    "packaging/__init__.py": "",
    "packaging/version.py": (
        "def Version(text): return [int(part) for part in text.split('.')]\n"
    ),
    "click.py": "class Context:\n    def __init__(self, *a, **k): ...\n",
    "omnibase_core/__init__.py": "",
    "omnibase_core/cli/__init__.py": "",
    "omnibase_core/cli/cli_commands.py": (
        "class cli:\n"
        "    @staticmethod\n    def list_commands(ctx): return ['tui']\n"
        "    @staticmethod\n    def get_command(ctx, name): return name\n"
    ),
}
_BROKEN = {
    **_PARTS,
    "omnibase_core/cli/cli_commands.py": "raise ImportError('no gone')\n",
}

#: ``onex update`` as the installed onex runs it: from inside the tool's environment.
_UPDATE = f"""
import os
import signal
import sys
import time
sys.path.insert(0, {str(Path(__file__).resolve().parents[2] / "src")!r})
signal.signal(signal.SIGINT, signal.default_int_handler)  # a test run may ignore it
signal.signal(signal.SIGHUP, signal.SIG_IGN if "NOHUP" in os.environ else signal.SIG_DFL)
sys.prefix = sys.argv[1]
from omnimarket.nodes.node_onex_update_effect.cli import update_command
from omnimarket.nodes.node_onex_update_effect.handlers import handler_onex_update
handler_onex_update._LONG_SECONDS = 1  # not a minute
if "SLOW_DISK" in os.environ:  # the last step takes its time, after the new one is in place
    put_in_place = handler_onex_update.put_in_place
    def slowly(*places):
        put_in_place(*places)
        time.sleep(3)
    handler_onex_update.put_in_place = slowly
if "BAD_DISK" in os.environ:  # and it fails when the old one is gone already
    def lost(_new, live, _launchers):
        (live / "bin" / "onex").unlink()
        raise OSError(5, "Input/output error")
    handler_onex_update.put_in_place = lost
update_command(["--yes", "--index-url", sys.argv[2], *sys.argv[3:]], prog_name="onex update")
"""


def _uv() -> str:
    found = shutil.which("uv")
    assert found, "this test needs uv, as onex itself does"
    return found


def _python(version: str) -> str:
    """An interpreter of ``version`` on this computer; nothing is downloaded."""
    if f"{sys.version_info.major}.{sys.version_info.minor}" == version:
        return os.path.realpath(sys._base_executable)
    told = subprocess.run(
        [_uv(), "python", "find", "--no-python-downloads", version],
        capture_output=True,
        text=True,
        check=False,
    )
    if not told.returncode:
        return os.path.realpath(told.stdout.strip())
    # GitHub's computers keep the other versions in a folder that is not on PATH.
    kept = Path(os.environ.get("RUNNER_TOOL_CACHE") or os.devnull) / "Python"
    for found in sorted(kept.glob(f"{version}.*/*/bin/python{version}")):
        if not subprocess.run(
            [found, "-V"], capture_output=True, check=False
        ).returncode:
            return os.path.realpath(found)
    pytest.skip(f"no Python {version} on this computer")


class Machine:
    """A home folder with an onex that uv installed, and the index it came from."""

    def __init__(self, root: Path, index: PackageIndex) -> None:
        self.root = root
        self.index = index
        self.home = root / "home"
        self.home.mkdir()
        self.path = root / "path"
        self.path.mkdir()
        for name, target in {f"python{PYTHON}": _python(PYTHON), "uv": _uv()}.items():
            (self.path / name).symlink_to(target)
        self.launchers = self.home / ".local/bin"
        self.data = self.home / ".local/share/uv"
        self.live = self.data / "tools/omninode-onex"
        self.env = {
            "HOME": str(self.home),
            "PATH": f"{self.path}:/usr/bin:/bin",
            "UV_DEFAULT_INDEX": f"{index.url}/simple",
            "UV_PYTHON_DOWNLOADS": "never",
            "UV_PYTHON_PREFERENCE": "only-system",
            "LANG": "C.UTF-8",
        }

    def another_python(self) -> str:
        """The same Python at another place, which uv takes for another one."""
        real = Path(_python(PYTHON))
        place = self.root / "another"
        (place / "bin").mkdir(parents=True)
        shutil.copy2(real, place / "bin" / real.name)
        (place / "lib").symlink_to(real.parent.parent / "lib")
        return str(place / "bin" / real.name)

    def uv(self, *args: str) -> str:
        done = subprocess.run(
            [_uv(), *args], env=self.env, capture_output=True, text=True, check=False
        )
        assert done.returncode == 0, done.stderr
        return done.stdout

    def install(self, python: str, *more: str) -> None:
        self.uv("tool", "install", "--python", python, *more, f"omninode-onex=={OLD}")
        assert self.onex() == f"onex {OLD}"

    def onex(self, command: str = "onex") -> str:
        """What the launcher on PATH answers, or why it does not."""
        launcher = self.launchers / command
        if not launcher.exists():
            return "no onex"
        done = subprocess.run(
            [str(launcher)], env=self.env, capture_output=True, text=True, check=False
        )
        return (done.stdout + done.stderr).strip()

    def update(self, *args: str, **env: str) -> subprocess.Popen[str]:
        return subprocess.Popen(
            [
                sys.executable,
                "-c",
                _UPDATE,
                str(self.live),
                f"{self.index.url}/pypi",
                *args,
            ],
            env={**self.env, **env},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )

    def leftovers(self) -> list[str]:
        """What stays there. The old onex is deleted while the new one works already."""
        _until(lambda: not self.beside(), 20)
        return self.beside()

    def beside(self) -> list[str]:
        """What lies beside uv's own folders and beside the tool."""
        beside = {path.name for path in self.data.iterdir()} - {"tools"}
        tools = {path.name for path in (self.data / "tools").iterdir()}
        return sorted(beside | (tools - {"omninode-onex", ".lock", ".gitignore"}))


def _publish(index: PackageIndex, version: str, **more: object) -> None:
    parts = more.get("parts", _PARTS)
    commands = more.get("commands", {"onex": "onex_program:main"})
    assert isinstance(parts, dict)
    assert isinstance(commands, dict)
    index.add(
        "omnimarket",
        version,
        {**parts, "omnimarket/large.bin": os.urandom(_LARGE)},
    )
    index.add(
        "omninode-onex",
        version,
        {"onex_program.py": f"def main():\n    print('onex {version}')\n"},
        requires=[f"omnimarket=={version}"],
        commands=commands,
    )


@pytest.fixture
def machine(tmp_path: Path) -> Iterator[Machine]:
    with PackageIndex(tmp_path / "wheels") as index:
        _publish(index, OLD)
        yield Machine(tmp_path, index)


def _until(happened: Callable[[], bool], seconds: float = 60.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if happened():
            return True
        time.sleep(0.02)
    return False


def _in_the_middle(machine: Machine, after: int = 200_000) -> bool:
    """The large part of the new version is on its way and not there yet."""
    sent = machine.index.sent[f"omnimarket-{NEW}-py3-none-any.whl"]
    return after < sent < _LARGE


@pytest.mark.parametrize("python", ["the same", "another"])
@pytest.mark.parametrize("how", ["ctrl+c", "killed", "the connection is gone"])
def test_ac228_a_stopped_update_leaves_the_onex_that_works(
    machine: Machine, python: str, how: str
) -> None:
    """F1, F2, F7."""
    machine.install(
        machine.another_python() if python == "another" else _python(PYTHON)
    )
    _publish(machine.index, NEW)
    machine.index.rate = SLOW
    update = machine.update()
    # The wait is explained after one second. A fast computer is in the middle before that.
    late = partial(_in_the_middle, machine, after=3 * SLOW)
    assert _until(lambda: late() or update.poll() is not None)
    assert update.poll() is None, update.communicate()[0]
    assert machine.onex() == f"onex {OLD}", "while the new one is on its way"
    if how == "ctrl+c":  # a terminal sends it to everything that runs in it
        os.killpg(update.pid, signal.SIGINT)
    elif how == "killed":
        update.kill()
    else:
        machine.index.gone = True
    said, _ = update.communicate(timeout=120)
    assert machine.onex() == f"onex {OLD}", said
    keeps = f"You can stop at any time: onex {OLD} keeps working until the new one"
    assert said.count(keeps) == 1, said  # F5
    if how != "killed":
        assert f"onex {OLD} is still installed" in " ".join(said.split()), said
        assert update.returncode != 0
        assert "Traceback" not in said
        assert machine.leftovers() == []


def test_ac228_what_a_killed_update_left_goes_with_the_next_one(
    machine: Machine,
) -> None:
    """F7."""
    machine.install(_python(PYTHON))
    _publish(machine.index, NEW)
    machine.index.rate = SLOW
    update = machine.update()
    assert _until(lambda: _in_the_middle(machine))
    os.killpg(update.pid, signal.SIGKILL)
    update.communicate(timeout=60)
    assert machine.onex() == f"onex {OLD}"
    machine.index.rate = None
    again = machine.update()
    said, _ = again.communicate(timeout=120)
    assert again.returncode == 0, said
    assert machine.onex() == f"onex {NEW}"
    assert machine.leftovers() == []


@pytest.mark.parametrize("python", ["the same", "another"])
def test_ac228_onex_answers_all_the_time_while_it_is_updated(
    machine: Machine, python: str
) -> None:
    """F1, F7, F11: the new version takes its place in one step, and uv knows it."""
    machine.install(
        machine.another_python() if python == "another" else _python(PYTHON)
    )
    _publish(machine.index, NEW)
    machine.index.rate = 2_000_000
    answers: list[str] = []
    ended = threading.Event()

    def ask() -> None:
        while not ended.is_set():
            answers.append(machine.onex())

    asking = threading.Thread(target=ask)
    asking.start()
    try:
        update = machine.update()
        said, _ = update.communicate(timeout=120)
    finally:
        time.sleep(0.3)
        ended.set()
        asking.join()
    assert update.returncode == 0, said
    assert f"Updated to onex {NEW}. Your settings and login stay." in said
    first = answers.index(f"onex {NEW}")
    assert set(answers[first:]) == {f"onex {NEW}"}
    # One start can fall into the very moment of the change.
    assert set(answers[: first - 1]) == {f"onex {OLD}"}, answers
    assert machine.leftovers() == []
    assert not any(str(machine.data / ".onex") in text for text in _texts(machine.live))
    assert f"omninode-onex v{NEW}\n- onex\n" in machine.uv("tool", "list")
    machine.uv("tool", "uninstall", "omninode-onex")
    assert not machine.live.exists()
    assert not (machine.launchers / "onex").is_symlink()


def _texts(live: Path) -> Iterator[str]:
    """The scripts and uv's record of an environment."""
    for path in (live / "uv-receipt.toml", *(live / "bin").iterdir()):
        if not path.is_symlink():
            yield path.read_text(encoding="utf-8", errors="replace")


def test_ac228_a_new_version_that_cannot_start_does_not_replace_the_old_one(
    machine: Machine,
) -> None:
    """F3."""
    machine.install(_python(PYTHON))
    _publish(machine.index, NEW, parts=_BROKEN)
    update = machine.update()
    said, _ = update.communicate(timeout=120)
    assert update.returncode == 1, said
    assert machine.onex() == f"onex {OLD}"
    text = " ".join(said.split())
    assert f"onex {NEW} cannot start on this computer, so onex {OLD} stays" in text
    assert machine.leftovers() == []


def test_ac228_launchers_come_and_go_with_the_commands(machine: Machine) -> None:
    """F12, F10."""
    machine.index.add("some-plugin", "1.4", {"some_plugin.py": ""})
    index = machine.index
    _publish(index, OLD, commands=dict.fromkeys(("onex", "gone"), "onex_program:main"))
    machine.install(_python(PYTHON), "--with", "some-plugin>=1")
    assert machine.onex("gone") == f"onex {OLD}"
    _publish(index, NEW, commands=dict.fromkeys(("onex", "fresh"), "onex_program:main"))
    update = machine.update()
    said, _ = update.communicate(timeout=120)
    assert update.returncode == 0, said
    assert machine.onex() == machine.onex("fresh") == f"onex {NEW}"
    assert not (machine.launchers / "gone").is_symlink()
    receipt = tomllib.loads((machine.live / "uv-receipt.toml").read_text())
    kept = [item["name"] for item in receipt["tool"]["requirements"]]
    assert kept == ["omninode-onex", "some-plugin"]
    places = {item["install-path"] for item in receipt["tool"]["entrypoints"]}
    assert places == {str(machine.launchers / n) for n in ("onex", "fresh")}


def test_ac228_a_command_never_takes_the_place_of_another_program(
    machine: Machine,
) -> None:
    """F12."""
    machine.install(_python(PYTHON))
    commands = dict.fromkeys(("onex", "fresh"), "onex_program:main")
    _publish(machine.index, NEW, commands=commands)
    taken = machine.launchers / "fresh"
    taken.write_text("#!/bin/sh\necho another program\n")
    update = machine.update()
    said, _ = update.communicate(timeout=120)
    assert update.returncode == 1, said
    text = " ".join(said.split())
    assert f"{taken} belongs to another program, so onex {OLD} stays" in text
    assert "another program" in taken.read_text()
    assert machine.onex() == f"onex {OLD}"
    assert machine.leftovers() == []


@pytest.mark.parametrize("why", ["another installation", "a folder of someone else"])
def test_ac228_an_update_that_cannot_work_there_says_so(
    machine: Machine, why: str
) -> None:
    """F13, F14."""
    machine.install(_python(PYTHON))
    _publish(machine.index, NEW)
    tools = machine.data / "tools"
    with (tools / ".lock").open("a") as lock:
        if why == "another installation":
            fcntl.flock(lock, fcntl.LOCK_EX)
            expected = "Another installation is running on this computer"
        else:
            if os.geteuid() == 0:
                pytest.skip("root may write everywhere")
            machine.data.chmod(0o500)
            tools.chmod(0o500)
            expected = f"onex could not write to {tools}"
        try:
            update = machine.update()
            said, _ = update.communicate(timeout=60)
        finally:
            machine.data.chmod(0o755)
            tools.chmod(0o755)
    assert update.returncode == 1, said
    assert f"{expected}, so onex {OLD} stays" in " ".join(said.split())
    assert machine.onex() == f"onex {OLD}"
    assert machine.leftovers() == []


@pytest.mark.parametrize("commands", ["one more", "one less"])
def test_ac228_a_folder_of_commands_that_cannot_be_written(
    machine: Machine, commands: str
) -> None:
    """F19: only a new command needs that folder."""
    if os.geteuid() == 0:
        pytest.skip("root may write everywhere")
    versions = [("onex",), ("onex", "other")]
    before, after = versions if commands == "one more" else reversed(versions)
    index = machine.index
    _publish(index, OLD, commands=dict.fromkeys(before, "onex_program:main"))
    machine.install(_python(PYTHON))
    _publish(index, NEW, commands=dict.fromkeys(after, "onex_program:main"))
    machine.launchers.chmod(0o500)
    try:
        update = machine.update()
        said, _ = update.communicate(timeout=60)
    finally:
        machine.launchers.chmod(0o755)
    if commands == "one more":
        assert update.returncode == 1, said
        text = " ".join(said.split())
        assert (
            f"onex could not write to {machine.launchers}, so onex {OLD} stays" in text
        )
        assert machine.onex() == f"onex {OLD}"
    else:
        assert update.returncode == 0, said
        assert machine.onex() == f"onex {NEW}"
    assert machine.leftovers() == []


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP])
def test_ac228_an_update_that_is_ended_from_outside_ends_its_download(
    machine: Machine, number: signal.Signals
) -> None:
    """F20."""
    machine.install(_python(PYTHON))
    _publish(machine.index, NEW)
    machine.index.rate = SLOW
    update = machine.update()
    assert _until(lambda: _in_the_middle(machine))
    update.send_signal(number)  # to the command alone, as kill does
    said, _ = update.communicate(timeout=60)
    assert f"onex {OLD} is still installed" in " ".join(said.split()), said
    with pytest.raises(ProcessLookupError):  # no program that it started is there
        os.killpg(update.pid, 0)
    assert machine.leftovers() == []
    assert machine.onex() == f"onex {OLD}"


def test_ac228_an_update_with_nohup_outlives_its_terminal(machine: Machine) -> None:
    """F20."""
    machine.install(_python(PYTHON))
    _publish(machine.index, NEW)
    machine.index.rate = SLOW
    update = machine.update(NOHUP="yes")
    assert _until(lambda: _in_the_middle(machine))
    os.killpg(update.pid, signal.SIGHUP)
    machine.index.rate = None
    said, _ = update.communicate(timeout=60)
    assert update.returncode == 0, said
    assert machine.onex() == f"onex {NEW}"


#: An update prepares the new onex beside the folder of the tools, or in it when only that
#: one can be written.
PLACES = pytest.mark.parametrize("place", [".", "tools"])


def leave_an_old_onex(machine: Machine, place: str) -> None:
    """As an update leaves it that is killed while it removes the old onex."""
    ended = subprocess.Popen(["true"])
    ended.wait()  # its number belongs to no program now
    old = machine.data / place / f"onex-update-{ended.pid}/tools/omninode-onex"
    shutil.copytree(machine.live, old, symlinks=True)


@PLACES
@pytest.mark.parametrize(
    ("asked", "answer"),
    [
        ((), f"Version {OLD} already installed"),
        (("--to", "0.0.1"), f"onex {OLD} is newer than 0.0.1; nothing was changed."),
    ],
    ids=["the same", "an older one"],
)
def test_ac228_what_a_killed_update_left_goes_although_nothing_is_newer(
    machine: Machine, place: str, asked: tuple[str, ...], answer: str
) -> None:
    """F21."""
    machine.install(_python(PYTHON))
    leave_an_old_onex(machine, place)
    for only_look in (True, False):
        update = machine.update(*asked, *(["--check"] if only_look else []))
        said, _ = update.communicate(timeout=60)
        assert answer in said
        assert bool(machine.beside()) is only_look, said
    assert machine.onex() == f"onex {OLD}"


def prepared_by_one_that_runs(machine: Machine) -> Path:
    """The folder of an update that belongs to a program that runs: this one."""
    folder = machine.data / f"onex-update-{os.getpid()}"
    folder.mkdir()
    (folder / "half").write_text("a download")
    return folder


def test_ac228_the_folder_of_an_update_that_runs_stays(machine: Machine) -> None:
    """F22."""
    machine.install(_python(PYTHON))
    folder = prepared_by_one_that_runs(machine)
    said, _ = machine.update().communicate(timeout=60)
    assert f"Version {OLD} already installed" in said
    assert (folder / "half").exists(), said


def test_ac228_ctrl_c_in_the_last_moment_names_the_onex_that_is_installed(
    machine: Machine,
) -> None:
    """F2: the new one is in place already."""
    machine.install(_python(PYTHON))
    _publish(machine.index, NEW)
    update = machine.update(SLOW_DISK="yes")
    assert _until(lambda: machine.onex() == f"onex {NEW}")
    os.killpg(update.pid, signal.SIGINT)
    said, _ = update.communicate(timeout=60)
    assert update.returncode == 130, said
    text = " ".join(said.split())
    assert f"onex {NEW} was already in place when you stopped the update." in text
    assert machine.leftovers() == []


@pytest.mark.parametrize("ends", ["another runs", "stopped", "no connection"])
def test_ac228_a_message_names_the_onex_that_is_there_now(
    machine: Machine, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    """F25."""
    machine.install(_python(PYTHON))
    _publish(machine.index, NEW)
    for name, value in machine.env.items():
        monkeypatch.setenv(name, value)
    request = ModelOnexUpdateRequest(index_url=f"{machine.index.url}/pypi")
    handler = HandlerOnexUpdate(tool_env=machine.live, home=machine.home)
    plan = handler.plan(request)
    assert plan.installed == OLD
    machine.uv("tool", "install", "--python", _python(PYTHON), f"omninode-onex=={NEW}")
    stop = threading.Event()
    if ends == "stopped":
        stop.set()
    if ends == "no connection":
        machine.uv("cache", "clean")
        monkeypatch.setenv("UV_DEFAULT_INDEX", "http://127.0.0.1:9/simple")
        monkeypatch.setenv("UV_HTTP_RETRIES", "0")
    with (machine.data / "tools/.lock").open("a") as lock:
        if ends == "another runs":
            fcntl.flock(lock, fcntl.LOCK_EX)
        with pytest.raises(OnexUpdateRefusedError) as refused:
            handler.apply(request, plan, None, stop)
    assert f"onex {NEW} " in refused.value.message
    assert OLD not in refused.value.message


def test_ac228_an_onex_that_is_not_complete_is_not_said_to_stay(
    machine: Machine,
) -> None:
    """F26."""
    machine.install(_python(PYTHON))
    _publish(machine.index, NEW)
    update = machine.update(BAD_DISK="yes")
    said, _ = update.communicate(timeout=60)
    text = " ".join(said.split())
    assert update.returncode == 1, said
    assert "onex is not complete now" in text
    assert INSTALL_LINE in text
    assert "stays" not in text
    assert "still installed" not in text
