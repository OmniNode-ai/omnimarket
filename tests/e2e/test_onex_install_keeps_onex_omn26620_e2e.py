# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The install line never takes away the onex that works (OMN-26620 AC228).

The rendered installer in a real terminal, with the real uv, a package index on this
computer that can be slow, and tiny packages. On 2026-12-24 the install line was started
after a stopped update: it asked for Python 3.12, uv removed what was there and downloaded
for minutes behind a bar that moved with the clock alone.

Failure modes, listed before the code (F1 to F12 are those of the update's tests):
  F2  the install is stopped, killed or loses its connection, and no onex is left, or nothing
      says which one is installed.
  F3  the new version cannot start, and the old one is replaced all the same.
  F4  the bar moves although nothing arrives, or does not say what is being done.
  F5  a long wait is not explained.
  F7  the preparation leaves a folder behind, or uv no longer knows onex.
  F8  a first installation that is stopped leaves half an onex, or no onex can be installed
      where there was none.
  F13 an ``onex update`` runs at the same time, and both change the same files.
  F17 up to 0.0.9 an update changed the files in place. One that was stopped there lists the
      new version although parts of it are missing, and the installer has nothing to do.
  F19 the folder of the commands cannot be written: a first onex has no command, and an
      installed one is replaced while the message says that it stays.
  F21 a killed install left the old onex, and nothing removes it until the next release.
  F22 what an update that still runs has prepared is taken for a leftover.
  F27 ctrl+c comes in the instant in which a $( ) ends. bash 5 forgets it then, and the
      install goes on. Seen on 2026-12-25: 21 of 400 on a busy computer.

Amended 2026-12-25 (OMN-26620 AC235): in a terminal the install line now asks first. The test answers the
first menu with Enter (install or update) and leaves the last one with esc; where nothing is
newer it passes --yes, which asks nothing. The sentences are those of the approved screens:
"onex <version> is installed." and "Stopped." for "Install cancelled.".
"""

from __future__ import annotations

import fcntl
import json
import os
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import termios
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_onex_installer_render_compute.handlers.handler_onex_installer_render import (
    HandlerOnexInstallerRender,
)
from omnimarket.nodes.node_onex_installer_render_compute.models.model_onex_installer import (
    ModelOnexInstallerRequest,
)
from omnimarket.nodes.node_onex_update_effect.handlers.handler_onex_update import (
    PYTHON,
)
from tests.e2e.slow_package_index import PackageIndex
from tests.e2e.test_onex_update_keeps_onex_omn26620_e2e import (
    _BROKEN,
    NEW,
    OLD,
    PLACES,
    SLOW,
    Machine,
    _in_the_middle,
    _publish,
    _python,
    _until,
    leave_an_old_onex,
    prepared_by_one_that_runs,
)

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(300)]

_REQUEST = Path(__file__).resolve().parents[2] / "packages/omninode-onex/installer.json"
_CONTROL = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")
#: A test run in the background ignores Ctrl+C, and bash cannot undo that by itself.
_AT_A_TERMINAL = """
import fcntl
import os
import signal
import sys
import termios
signal.signal(signal.SIGINT, signal.SIG_DFL)
fcntl.ioctl(1, termios.TIOCSCTTY, 0)
os.execv(sys.argv[1], sys.argv[1:])
"""


class _InstallLine:
    """``curl … | bash`` in a terminal of 90 columns: the script on standard input."""

    def __init__(
        self,
        machine: Machine,
        *args: str,
        slow_disk: bool = False,
        **changed: str,
    ) -> None:
        request = ModelOnexInstallerRequest.model_validate(
            {**json.loads(_REQUEST.read_text()), "python": PYTHON}
        )
        text = HandlerOnexInstallerRender().handle(request).script
        for name, value in changed.items():
            text, found = re.subn(rf"(?m)^{name}=.*$", f"{name}={value}", text)
            assert found == 1, name
        if slow_disk:  # the last step takes its time, after the new one is in place
            step = "put_in_place(Path(options.new), live, Path(options.launchers))\n"
            text, found = re.subn(
                rf"(?m)^( +){re.escape(step)}", r"\g<0>\1time.sleep(3)\n", text
            )
            assert found == 1
        script = machine.root / "install.sh"
        script.write_text(text)
        self._screen, inside = pty.openpty()
        fcntl.ioctl(inside, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 90, 0, 0))
        with script.open("rb") as piped:
            self.run = subprocess.Popen(
                [sys.executable, "-c", _AT_A_TERMINAL, "/bin/bash", "-s", "--", *args],
                env={
                    **machine.env,
                    "TERM": "xterm-256color",
                    "SHELL": "/bin/bash",
                    "ONEX_INSTALL_INDEX_URL": f"{machine.index.url}/pypi",
                },
                stdin=piped,
                stdout=inside,
                stderr=inside,
                start_new_session=True,
            )
        os.close(inside)
        self._drawn = b""
        #: The menus still to answer: Enter installs, esc leaves the last one.
        self._menus = [("esc cancel", "\r"), ("esc close", "\x1b")]

    def text(self) -> str:
        """Everything that was drawn so far, without the colours."""
        while select.select([self._screen], [], [], 0)[0]:
            try:
                more = os.read(self._screen, 65536)
            except OSError:  # Linux says so when the last program has left
                break
            if not more:
                break
            self._drawn += more
        shown = _CONTROL.sub("", self._drawn.decode("utf-8", "ignore"))
        if self._menus and self._menus[0][0] in shown:
            self.press(self._menus.pop(0)[1])
        return shown

    def percents(self) -> list[int]:
        return [int(found) for found in re.findall(r"(\d+)%", self.text())]

    def press(self, keys: str) -> None:
        os.write(self._screen, keys.encode())

    def until(self, happened: Callable[[], bool], seconds: float = 60) -> None:
        """Read the screen until something has happened, as a terminal does."""

        def now() -> bool:
            self.text()
            return happened()

        assert _until(now, seconds), self.text()

    def end(self, seconds: float = 120) -> tuple[int, str]:
        """Wait for the end; the exit code, and the text with single spaces."""
        self.until(lambda: self.run.poll() is not None, seconds)
        return self.run.wait(), " ".join(self.text().split())

    def close(self) -> None:
        if self.run.poll() is None:
            os.killpg(self.run.pid, signal.SIGKILL)
        self.run.wait(20)
        os.close(self._screen)


@pytest.fixture
def machine(tmp_path: Path) -> Iterator[Machine]:
    with PackageIndex(tmp_path / "wheels") as index:
        _publish(index, OLD)
        yield Machine(tmp_path, index)


@pytest.fixture
def install_line(machine: Machine) -> Iterator[Callable[..., _InstallLine]]:
    started: list[_InstallLine] = []

    def start(*args: str, **how: Any) -> _InstallLine:
        started.append(_InstallLine(machine, *args, **how))
        return started[-1]

    yield start
    for line in started:
        line.close()


def _leftovers(machine: Machine) -> list[str]:
    """What lies beside uv's folders, also when there is no tools folder yet."""
    return machine.leftovers() if (machine.data / "tools").is_dir() else []


@pytest.mark.parametrize("python", ["the same", "another"])
@pytest.mark.parametrize("how", ["ctrl+c", "killed", "the connection is gone"])
def test_ac228_a_stopped_install_leaves_the_onex_that_works(
    machine: Machine, install_line: Callable[..., _InstallLine], python: str, how: str
) -> None:
    """F1, F2, F7."""
    machine.install(
        machine.another_python() if python == "another" else _python(PYTHON)
    )
    _publish(machine.index, NEW)
    machine.index.rate = SLOW
    line = install_line()
    line.until(lambda: _in_the_middle(machine) or line.run.poll() is not None)
    assert line.run.poll() is None, line.text()
    assert machine.onex() == f"onex {OLD}", "while the new one is on its way"
    if how == "ctrl+c":
        line.press("\x03")
    elif how == "killed":
        os.killpg(line.run.pid, signal.SIGKILL)
    else:
        machine.index.gone = True
    code, said = line.end()
    assert machine.onex() == f"onex {OLD}", said
    if how != "killed":
        assert f"onex {OLD} is still installed" in said, said
        assert code != 0
        assert _leftovers(machine) == []
        return
    machine.index.rate = None
    code, said = install_line().end()
    assert code == 0, said
    assert machine.onex() == f"onex {NEW}"
    assert _leftovers(machine) == []


#: What the installer does again and again, without its pauses, so that ctrl+c meets every
#: instant of it.
_AGAIN = {
    "the bar": """
LIVE_BAR=1
while :; do draw_bar 25 Installing; done""",
    "what uv says": """
sleep() { :; }
ASIDE="$TMP_DIR/aside" UV=/bin/sleep LIVE_BAR=1
run_with_bar 25 85 "$UV" 60""",
    "the steps": """
ASK=1 PHASE=load LOAD_ALL=9000000 LOAD_THERE=1000000 LOAD_SPEED=1000000 LOAD_LEFT=8
while :; do follow_program "$TMP_DIR/progress"; screen_running; done""",
    "a menu": """
ASK=1
take_terminal
menu : "esc cancel" "Install|" "Cancel|"
printf 'went on'""",
}
_TRIES = 60


def _again(folder: Path, what: str) -> Path:
    """The installer's own functions, with ``what`` in the place of an installation."""
    request = ModelOnexInstallerRequest.model_validate_json(_REQUEST.read_text())
    text, called, _ = (
        HandlerOnexInstallerRender().handle(request).script.rpartition('\nmain "$@"')
    )
    assert called
    script = folder / "again.sh"
    script.write_text(
        f"{text}\nset_look\nmake_tmp\ntrap cleanup EXIT\ntrap on_interrupt INT TERM HUP\n"
        f'start_log\n: >"$TMP_DIR/progress"\nprintf "ready"{what}\n'
    )
    return script


def _pressed(script: Path, *keys: tuple[bytes, float, bytes]) -> tuple[int | None, str]:
    """Press each of ``keys``: after which words, how much later, what. The exit code, or None
    when 5 s after the last one the script still runs; and what was drawn."""
    screen, inside = pty.openpty()
    run = subprocess.Popen(
        [sys.executable, "-c", _AT_A_TERMINAL, "/bin/bash", str(script)],
        env={
            "HOME": str(script.parent),
            "PATH": "/usr/bin:/bin",
            "TERM": "xterm-256color",
            "LANG": "C.UTF-8",
        },
        stdin=inside,
        stdout=inside,
        stderr=inside,
        start_new_session=True,
    )
    os.close(inside)
    drawn, left, press_at, until = b"", list(keys), 0.0, time.monotonic() + 20
    try:
        while time.monotonic() < until:
            over = run.poll() is not None  # first, so that its last words are read too
            waits = select.select([screen], [], [], 0.01)[0]
            new = os.read(screen, 65536) if waits else b""
            if over and not new:
                break
            drawn += new
            if left and not press_at and left[0][0] in drawn:
                press_at = time.monotonic() + left[0][1]
            if left and press_at and time.monotonic() > press_at:
                os.write(screen, left.pop(0)[2])
                press_at, until = 0.0, time.monotonic() + 5
    except OSError:  # Linux says so when the last program has left
        run.wait(5)
    finally:
        if run.poll() is None:
            os.killpg(run.pid, signal.SIGKILL)
            run.wait(5)
            run.returncode = None
        os.close(screen)
    return run.returncode, drawn.decode("utf-8", "replace")


@pytest.mark.parametrize("what", _AGAIN)
def test_ac228_ctrl_c_is_never_lost(tmp_path: Path, what: str) -> None:
    """F27."""
    script = _again(tmp_path, _AGAIN[what])
    # Until its last line is drawn, a menu only opens: it does that once, not again and again.
    there = b"esc cancel" if what == "a menu" else b"ready"
    with ThreadPoolExecutor(6) as together:
        ends = list(
            together.map(
                lambda number: _pressed(script, (there, number / 400, b"\x03"))[0],
                range(_TRIES),
            )
        )
    assert ends == [130] * _TRIES, f"{ends.count(None)} of {_TRIES} were lost"


#: A menu that takes its time to draw itself again, and to give the terminal back.
_SLOW_MENU = """
ASK=1
take_terminal
slowly() { printf '%s' "$1"; command sleep 1; }
stty() {
    case "$1" in *:*) slowly closing ;; esac
    command stty "$@"
}
screen() { [ -z "$KEY" ] || slowly drawing; }
menu screen "esc cancel" "Install|" "Cancel|"
printf 'went on'
while :; do pause; done"""
_DOWN, _ENTER, _CTRL_C = b"\x1b[B", b"\r", b"\x03"


@pytest.mark.parametrize(
    "keys",
    [
        [(b"esc cancel", 0.1, _CTRL_C)],
        [(b"esc cancel", 0.1, _ENTER + _CTRL_C)],
        [(b"esc cancel", 0.1, _DOWN + _CTRL_C)],
        [(b"esc cancel", 0.1, b"\x1b" + _CTRL_C)],
        [(b"esc cancel", 0.1, _ENTER + b"x" * 3000 + _CTRL_C)],
        [(b"esc cancel", 0.1, _DOWN), (b"drawing", 0.1, _CTRL_C)],
        [(b"esc cancel", 0.1, _ENTER), (b"closing", 0.1, _CTRL_C)],
        [(b"esc cancel", 0.1, _ENTER), (b"went on", 0.1, _CTRL_C)],
    ],
    ids=[
        "alone",
        "behind enter",
        "behind an arrow",
        "behind esc",
        "behind enter and a long text",
        "while it draws",
        "while it closes",
        "after it",
    ],
)
def test_ac228_ctrl_c_stops_a_menu_also_before_its_program_ends(
    tmp_path: Path, keys: list[tuple[bytes, float, bytes]]
) -> None:
    """F74. In a menu ctrl+c is a key: it waits in the terminal, so it cannot be lost there.
    The programs that read the keys have ended when it is acted on, so none lives on (F75)."""
    code, drawn = _pressed(_again(tmp_path, _SLOW_MENU), *keys)
    assert code == 130, drawn
    assert "Stopped. Nothing was changed." in drawn
    assert ("went on" in drawn) == (keys[-1][0] == b"went on"), drawn


@pytest.mark.parametrize(
    ("fails", "keys"),
    [
        # Then the menu waits for a whole line, before it is drawn.
        ("-g", [(b"ready", 1, _CTRL_C)]),
        ("-echo", [(b"ready", 1, _CTRL_C)]),
        ("*:*", [(b"esc cancel", 0.1, _ENTER)]),
    ],
    ids=["reading the terminal", "changing the terminal", "giving ctrl+c back"],
)
def test_ac228_ctrl_c_never_stays_a_key_when_stty_fails(
    tmp_path: Path, fails: str, keys: list[tuple[bytes, float, bytes]]
) -> None:
    """F74. When stty fails once, ctrl+c still stops the installer, or the installer stops."""
    once = f"""
stty() {{
    case "$1" in
        {fails}) if [ ! -e "$TMP_DIR/failed" ]; then : >"$TMP_DIR/failed"; return 1; fi ;;
    esac
    command stty "$@"
}}"""
    code, drawn = _pressed(
        _again(tmp_path, once + _SLOW_MENU.replace("stty() {", "unused() {")), *keys
    )
    assert code == 130, drawn
    assert "went on" not in drawn


def test_ac228_a_first_install_that_is_stopped_leaves_nothing(
    machine: Machine, install_line: Callable[..., _InstallLine]
) -> None:
    """F8."""
    machine.index.rate = SLOW
    line = install_line()
    sent = machine.index.sent
    line.until(lambda: sent[f"omnimarket-{OLD}-py3-none-any.whl"] > 200_000)
    line.press("\x03")
    code, said = line.end()
    assert code == 130, said
    assert "Stopped. Nothing was changed." in said
    assert machine.onex() == "no onex"
    assert not (machine.launchers / "onex").is_symlink()
    assert not machine.live.exists()
    assert _leftovers(machine) == []
    machine.index.rate = None
    code, said = install_line().end()
    assert code == 0, said
    assert machine.onex() == f"onex {OLD}"
    assert _leftovers(machine) == []


@pytest.mark.parametrize("python", ["the same", "another"])
def test_ac228_the_new_version_takes_the_place_and_uv_knows_it(
    machine: Machine, install_line: Callable[..., _InstallLine], python: str
) -> None:
    """F7, F11."""
    machine.install(
        machine.another_python() if python == "another" else _python(PYTHON)
    )
    _publish(machine.index, NEW)
    code, said = install_line().end()
    assert code == 0, said
    assert f"onex {NEW} is installed. It took" in said
    assert machine.onex() == f"onex {NEW}"
    assert _leftovers(machine) == []
    assert f"omninode-onex v{NEW}\n- onex\n" in machine.uv("tool", "list")
    machine.uv("tool", "uninstall", "omninode-onex")
    assert not machine.live.exists()
    assert not (machine.launchers / "onex").is_symlink()


def test_ac228_a_new_version_that_cannot_start_does_not_replace_the_old_one(
    machine: Machine, install_line: Callable[..., _InstallLine]
) -> None:
    """F3."""
    machine.install(_python(PYTHON))
    _publish(machine.index, NEW, parts=_BROKEN)
    code, said = install_line().end()
    assert code == 1, said
    assert machine.onex() == f"onex {OLD}"
    assert f"onex {NEW} cannot start on this computer" in said
    assert f"onex {OLD} is still installed" in said
    assert _leftovers(machine) == []


def test_ac228_the_bar_moves_with_what_arrives_and_names_the_step(
    machine: Machine, install_line: Callable[..., _InstallLine]
) -> None:
    """F4: the old bar crept from 25% to 84% in two minutes, whatever arrived."""
    machine.install(_python(PYTHON))
    _publish(machine.index, NEW)
    machine.index.rate = SLOW
    line = install_line()
    line.until(lambda: "Downloading" in line.text())
    first, started = line.percents()[-1], time.monotonic()
    line.until(lambda: time.monotonic() - started > 4)
    assert line.run.poll() is None, line.text()
    assert line.percents()[-1] == first, "nothing has arrived completely"
    shown = line.text().rpartition("\r")[2]
    assert re.search(rf" {first}% Downloading, 0 of 1 large files, 0:\d\d", shown)
    machine.index.rate = None
    code, said = line.end()
    assert code == 0, said
    assert line.percents() == sorted(line.percents())
    assert line.percents()[-1] == 100


def test_ac228_a_long_wait_is_explained_once(
    machine: Machine, install_line: Callable[..., _InstallLine]
) -> None:
    """F5."""
    machine.install(_python(PYTHON))
    _publish(machine.index, NEW)
    machine.index.rate = SLOW
    line = install_line(LONG_SECONDS="1")
    reasons = (
        "The package index answers slowly from here.",
        "The download takes a while from here.",
    )
    line.until(lambda: any(reason in line.text() for reason in reasons))
    assert line.run.poll() is None
    line.until(lambda: "Downloading" in line.text())
    machine.index.rate = None
    code, said = line.end()
    assert code == 0, said
    (why,) = (reason for reason in reasons if reason in said)
    assert said.count(why) == 1
    keeps = f"You can stop at any time: onex {OLD} keeps working"
    assert f"{why} {keeps} until the new one is ready." in said


@pytest.mark.parametrize("when", ["from the start", "at the end"])
def test_ac228_an_update_that_runs_at_the_same_time_is_left_alone(
    machine: Machine, install_line: Callable[..., _InstallLine], when: str
) -> None:
    """F13: ``onex update`` holds uv's own lock as long as it runs."""
    machine.install(_python(PYTHON))
    _publish(machine.index, NEW)
    machine.index.rate = SLOW if when == "at the end" else None
    with (machine.data / "tools/.lock").open("a") as lock:
        if when == "from the start":
            fcntl.flock(lock, fcntl.LOCK_EX)
        line = install_line(LOCK_SECONDS="1")
        if when == "at the end":
            line.until(lambda: _in_the_middle(machine))
            fcntl.flock(lock, fcntl.LOCK_EX)
            machine.index.rate = None
        code, said = line.end(30)
    assert code == 1, said
    assert "another installation is running on this computer" in said
    assert "Wait until it has ended, then run the same command again." in said
    assert machine.onex() == f"onex {OLD}"
    assert _leftovers(machine) == []


@pytest.mark.parametrize("there", ["no onex", "an older onex"])
def test_ac228_a_folder_of_commands_that_cannot_be_written(
    machine: Machine, install_line: Callable[..., _InstallLine], there: str
) -> None:
    """F19."""
    if os.geteuid() == 0:
        pytest.skip("root may write everywhere")
    if there == "no onex":
        machine.launchers.mkdir(parents=True)
        kept = "Nothing was installed."
    else:
        machine.install(_python(PYTHON))
        more = dict.fromkeys(("onex", "fresh"), "onex_program:main")
        _publish(machine.index, NEW, commands=more)
        kept = f"onex {OLD} is still installed."
    before = machine.onex()
    machine.launchers.chmod(0o500)
    try:
        code, said = install_line().end()
    finally:
        machine.launchers.chmod(0o755)
    assert code == 1, said
    assert "could not write to ~/.local/bin." in said
    assert kept in said
    assert machine.onex() == before
    assert _leftovers(machine) == []


@PLACES
@pytest.mark.parametrize(
    ("asked", "answer"),
    [
        ({}, f"Version {OLD} already installed"),
        ({"ONEX_VERSION": "0.0.1"}, f"onex {OLD} is newer than 0.0.1, so nothing"),
    ],
    ids=["the same", "an older one"],
)
def test_ac228_what_a_killed_install_left_goes_although_nothing_is_newer(
    machine: Machine,
    install_line: Callable[..., _InstallLine],
    place: str,
    asked: dict[str, str],
    answer: str,
) -> None:
    """F21."""
    machine.install(_python(PYTHON))
    leave_an_old_onex(machine, place)
    code, said = install_line("--yes", **asked).end()
    assert code == 0, said
    assert answer in said
    assert _leftovers(machine) == []


def test_ac228_the_folder_of_an_update_that_runs_stays(
    machine: Machine, install_line: Callable[..., _InstallLine]
) -> None:
    """F22."""
    machine.install(_python(PYTHON))
    folder = prepared_by_one_that_runs(machine)
    code, said = install_line("--yes").end()
    assert code == 0, said
    assert (folder / "half").exists(), said


def test_ac228_ctrl_c_in_the_last_moment_names_the_onex_that_is_installed(
    machine: Machine, install_line: Callable[..., _InstallLine]
) -> None:
    """F2: the new one is in place already."""
    machine.install(_python(PYTHON))
    _publish(machine.index, NEW)
    line = install_line(slow_disk=True)
    line.until(lambda: machine.onex() == f"onex {NEW}")
    line.press("\x03")
    code, said = line.end()
    assert code == 130, said
    assert f"onex {NEW} is installed; run the same command again to finish." in said
    assert _leftovers(machine) == []


def test_ac228_an_older_update_that_was_stopped_is_finished(
    machine: Machine, install_line: Callable[..., _InstallLine]
) -> None:
    """F17."""
    machine.install(_python(PYTHON))
    record = machine.live / "uv-receipt.toml"
    before = record.read_text()
    _publish(machine.index, NEW)
    machine.uv("tool", "install", "--python", _python(PYTHON), f"omninode-onex=={NEW}")
    record.write_text(before)  # uv writes it last
    (part,) = machine.live.glob("lib/python*/site-packages/click.py")
    part.unlink()
    line = install_line()
    # It does not work as it stands, so the menu offers to repair it.
    # The first screen has "esc close" too, so the last menu is known by a row of its own.
    line._menus = [("Repair it", "\r"), ("Complete commands", "\x1b")]
    # Asking for the text answers a menu as it appears.
    line.until(lambda: bool(line.text()) and not line._menus)
    code, said = line.end()
    assert code == 0, said
    assert f"onex {NEW} is installed. It took" in said
    assert part.is_file()
    code, said = install_line("--yes").end()
    assert code == 0, said
    assert f"Version {NEW} already installed" in said
