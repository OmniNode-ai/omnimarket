# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The install line asks in a terminal and nowhere else (OMN-26620 AC235, AC236).

The rendered installer, piped into bash in a real pseudo terminal, with the real uv, a
package index on this computer and tiny packages. What the screen shows is read as a
terminal shows it: what was drawn over is gone.

Failure modes, listed before the code:
  M1  a script, CI, a pipe or -y runs the install line, and a question waits for ever.
  M2  something is changed while the person has not answered.
  M3  keys that were typed before the menu was drawn answer it.
  M4  a key that means nothing answers, or cancels.
  M5  esc, ctrl+c, SIGTERM, SIGHUP or a closed terminal leave the terminal without cursor
      or echo, leave the installer running, or change something.
  M6  onex does not start on the terminal after "Start onex", because the script is a pipe.
  M7  an installed onex is updated, removed or replaced by an older one without being asked.
  M8  what was added for Tab stays after the installer removed onex.
  M9  sudo installs into the wrong home; root in a container is refused.
  M10 another onex first in PATH hides the new one, and nothing says so.
  M11 a folder cannot be written, and that is only seen after everything was loaded.
  M12 no internet, a proxy or a company certificate give a sentence that names nothing.
  M13 a window that is narrow or changes its size, a terminal without colour or UTF-8 gets
      a screen that cannot be read.
  M14 a computer that onex has no parts for is asked first, or loads them first.
  M15 ctrl+c in the menu after the installation says that something is left to finish.
  M16 lines that a person wrote go with those of the installer, or a startup file that is a
      link becomes a file of its own.
"""

from __future__ import annotations

import fcntl
import json
import os
import pty
import re
import select
import shlex
import shutil
import signal
import ssl
import struct
import subprocess
import sys
import termios
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
    _PARTS,
    NEW,
    OLD,
    Machine,
    _python,
)

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(300)]

_REQUEST = Path(__file__).resolve().parents[2] / "packages/omninode-onex/installer.json"
_SEQUENCE = re.compile(r"\x1b\[([0-9;?]*)([A-Za-z])")
UP, DOWN, ENTER, ESC = "\x1b[A", "\x1b[B", "\r", "\x1b"
#: A test run in the background ignores Ctrl+C, and bash cannot undo that by itself.
_AT_A_TERMINAL = """
import fcntl
import os
import signal
import sys
import termios
for number in (signal.SIGINT, signal.SIGHUP):  # a test run may ignore them
    signal.signal(number, signal.SIG_DFL)
fcntl.ioctl(1, termios.TIOCSCTTY, 0)
os.execv(sys.argv[1], sys.argv[1:])
"""
#: The command of the tiny onex: it says when it was started on a terminal, and answers
#: "completion" as onex does.
_PROGRAM = """import sys
def main():
    if sys.argv[1:2] == ["completion"]:
        print("complete -W 'setup login' onex")
    elif sys.argv[1:]:
        print("onex @V@")
    else:
        print("started on a terminal" if sys.stdin.isatty() else "started without one")
"""


def render(**changed: str) -> str:
    """The install script, with other values for some of its settings."""
    request = ModelOnexInstallerRequest.model_validate(
        {**json.loads(_REQUEST.read_text()), "python": PYTHON}
    )
    text = HandlerOnexInstallerRender().handle(request).script
    for name, value in changed.items():

        def put(_: re.Match[str], line: str = f"{name}={value}") -> str:
            return line

        text, found = re.subn(rf"(?m)^{name}=.*$", put, text)
        assert found == 1, name
    return text


def screen_of(drawn: str, width: int) -> str:
    """What a terminal of that width shows after these bytes."""
    lines: list[list[str]] = [[]]
    row = column = 0
    at = 0
    while at < len(drawn):
        found = _SEQUENCE.match(drawn, at)
        if found:
            numbers, last = found.group(1), found.group(2)
            count = int(numbers) if numbers.isdigit() else 1
            if last == "A":
                row = max(row - count, 0)
            elif last == "K":
                del lines[row][column:]
            elif last == "J" and numbers in ("", "0"):
                del lines[row][column:]
                del lines[row + 1 :]
            elif last == "J":
                lines, row, column = [[]], 0, 0
            elif last == "H":
                row = column = 0
            at = found.end()
            continue
        letter = drawn[at]
        at += 1
        if letter == "\r":
            column = 0
            continue
        if letter == "\n":
            row, column = row + 1, 0
        elif letter >= " ":
            if column >= width:
                row, column = row + 1, 0
        else:
            continue
        while row >= len(lines):
            lines.append([])
        if letter != "\n":
            lines[row].extend(" " * (column - len(lines[row])))
            lines[row][column : column + 1] = [letter]
            column += 1
    return "\n".join("".join(line).rstrip() for line in lines)


class Terminal:
    """``curl … | bash`` in a terminal: the script on standard input, and the keys."""

    def __init__(
        self,
        machine: Machine,
        *args: str,
        script: str | None = None,
        width: int = 100,
        early: str = "",
        **env: str,
    ) -> None:
        place = machine.root / "install.sh"
        place.write_text(script if script is not None else render())
        self._master, self._inside = pty.openpty()
        self.width = width
        self._size(width)
        self.before = termios.tcgetattr(self._inside)
        if early:
            os.write(self._master, early.encode())
        environment = {
            **machine.env,
            "TERM": "xterm-256color",
            "SHELL": "/bin/bash",
            "ONEX_INSTALL_INDEX_URL": f"{machine.index.url}/pypi",
            **env,
        }
        self._log = Path(environment["HOME"]) / ".onex" / "install.log"
        self._log_printed = False
        with place.open("rb") as piped:
            self.run = subprocess.Popen(
                [sys.executable, "-c", _AT_A_TERMINAL, "/bin/bash", "-s", "--", *args],
                env=environment,
                stdin=piped,
                stdout=self._inside,
                stderr=self._inside,
                start_new_session=True,
            )
        self._drawn = b""
        self._open = True

    def _size(self, width: int) -> None:
        fcntl.ioctl(
            self._inside, termios.TIOCSWINSZ, struct.pack("HHHH", 50, width, 0, 0)
        )

    def resize(self, width: int) -> None:
        self.width = width
        self._size(width)
        os.killpg(self.run.pid, signal.SIGWINCH)

    def raw(self) -> str:
        while self._open and select.select([self._master], [], [], 0.05)[0]:
            try:
                more = os.read(self._master, 65536)
            except OSError:
                break
            if not more:
                break
            self._drawn += more
        return self._drawn.decode("utf-8", "replace")

    def shown(self) -> str:
        """The screen. After a failed install it also prints install.log, for the report."""
        screen = screen_of(self.raw(), self.width)
        failed = self.run.poll() not in (None, 0)
        if failed and not self._log_printed and self._log.is_file():
            self._log_printed = True
            print(f"install.log:\n{self._log.read_text(errors='replace')}")
        return screen

    def said(self) -> str:
        """Everything that was ever drawn, without the sequences."""
        return " ".join(_SEQUENCE.sub(" ", self.raw()).split())

    def wait(self, words: str, seconds: float = 60) -> None:
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            if words in self.said():
                return
            if self.run.poll() is not None and words not in self.said():
                break
            time.sleep(0.05)
        raise AssertionError(f"{words!r} was not drawn:\n{self.shown()[-3000:]}")

    def until(self, happened: Callable[[], bool], seconds: float = 60) -> None:
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            self.raw()
            if happened():
                return
            time.sleep(0.05)
        raise AssertionError(self.shown()[-3000:])

    def press(self, *keys: str) -> None:
        for key in keys:
            time.sleep(0.25)
            os.write(self._master, key.encode())

    def stays(self, seconds: float = 1.5) -> None:
        """The installer waits for an answer."""
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            self.raw()
            assert self.run.poll() is None, self.shown()
            time.sleep(0.05)

    def end(self, seconds: float = 90) -> int:
        self.until(lambda: self.run.poll() is not None, seconds)
        self.raw()
        return self.run.wait()

    def restored(self) -> bool:
        """Line mode, echo and the cursor are as they were."""
        raw = self.raw()
        return termios.tcgetattr(self._inside)[3] == self.before[3] and raw.rfind(
            "\x1b[?25l"
        ) <= raw.rfind("\x1b[?25h")

    def hang_up(self) -> None:
        self._open = False
        os.close(self._master)

    def close(self) -> None:
        if self.run.poll() is None:
            os.killpg(self.run.pid, signal.SIGKILL)
        self.run.wait(20)
        if self._open:
            os.close(self._master)
        os.close(self._inside)


@pytest.fixture
def machine(tmp_path: Path) -> Iterator[Machine]:
    with PackageIndex(tmp_path / "wheels") as index:
        publish(index, OLD)
        yield Machine(tmp_path, index)


@pytest.fixture
def terminal(machine: Machine) -> Iterator[Callable[..., Terminal]]:
    started: list[Terminal] = []

    def start(*args: str, **how: Any) -> Terminal:
        started.append(Terminal(machine, *args, **how))
        return started[-1]

    yield start
    for one in started:
        one.close()


def publish(index: PackageIndex, version: str) -> None:
    index.add("omnimarket", version, {**_PARTS, "omnimarket/large.bin": b"0" * 1000})
    index.add(
        "omninode-onex",
        version,
        {"onex_program.py": _PROGRAM.replace("@V@", version)},
        requires=[f"omnimarket=={version}"],
        commands={"onex": "onex_program:main"},
    )


def have(machine: Machine, version: str = OLD) -> None:
    """An onex that is installed already."""
    machine.uv(
        "tool", "install", "--python", _python(PYTHON), f"omninode-onex=={version}"
    )
    assert installed(machine) == version


def installed(machine: Machine) -> str:
    """The version that the launcher on PATH answers with, or why it does not."""
    launcher = machine.launchers / "onex"
    if not launcher.exists():
        return "no onex"
    done = subprocess.run(
        [str(launcher), "--version"],
        env=machine.env,
        capture_output=True,
        text=True,
        check=False,
    )
    return (done.stdout + done.stderr).strip().removeprefix("onex ")


def untouched(machine: Machine) -> None:
    assert not (machine.home / ".onex").exists()
    assert not machine.live.exists()
    assert not (machine.home / ".bashrc").exists()


@pytest.mark.parametrize("how", ["-y", "--yes", "CI"])
def test_ac235_nothing_is_asked_where_nobody_answers(
    machine: Machine, terminal: Callable[..., Terminal], how: str
) -> None:
    """M1."""
    line = terminal(CI="true") if how == "CI" else terminal(how)
    assert line.end() == 0, line.shown()
    assert "\x1b[" not in line.raw()
    assert f"onex {OLD} is installed. It took 0:" in line.said()
    assert "To start: onex" in line.said()
    assert installed(machine) == OLD


def test_ac235_without_a_terminal_the_lines_are_plain(machine: Machine) -> None:
    """M1: a script or a job, with no terminal at all."""
    done = subprocess.run(
        ["/bin/bash"],
        input=render(),
        env={**machine.env, "ONEX_INSTALL_INDEX_URL": f"{machine.index.url}/pypi"},
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
        start_new_session=True,
    )
    assert done.returncode == 0, done.stderr
    assert "\x1b" not in done.stdout + done.stderr
    assert "\r" not in done.stdout
    assert f"onex {OLD} is installed. It took 0:" in done.stdout
    for step in ("Checking that onex starts: done", "Turning on the command"):
        assert step in done.stdout


@pytest.mark.parametrize("why", ["NO_COLOR", "no UTF-8", "narrow", "dumb"])
def test_ac235_a_terminal_that_cannot_show_a_menu_gets_plain_lines(
    machine: Machine, terminal: Callable[..., Terminal], why: str
) -> None:
    """M1, M13."""
    changes: dict[str, dict[str, Any]] = {
        "NO_COLOR": {"NO_COLOR": "1"},
        "no UTF-8": {"LC_ALL": "C"},
        "narrow": {"width": 40},
        "dumb": {"TERM": "dumb"},
    }
    how = changes[why]
    line = terminal(**how)
    assert line.end() == 0, line.shown()
    assert "\x1b[" not in line.raw()
    assert installed(machine) == OLD


def test_ac235_the_first_screen_changes_nothing_and_keys_do_what_they_say(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """M2, M4."""
    line = terminal()
    line.wait("esc cancel")
    shown = line.shown()
    for words in (
        "Welcome.",
        f"onex {OLD}",
        "Install",
        "Show every step first",
        "Cancel",
    ):
        assert words in shown, shown
    assert "~/.local/bin/onex" in shown
    line.press("x", " ", "q", "\x1b[C", "\x1b[D", "\x1b[3~")
    line.stays()
    untouched(machine)
    line.press(DOWN, DOWN, ENTER)
    assert line.end() == 0
    assert "Nothing was changed." in line.shown()
    assert line.restored()
    untouched(machine)


def test_ac235_keys_typed_before_the_menu_do_not_answer_it(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """M3."""
    line = terminal(early="\r\r\r")
    line.wait("esc cancel")
    line.stays(3)
    untouched(machine)


@pytest.mark.parametrize(
    "how", ["esc", "ctrl+c", "SIGTERM", "SIGHUP", "terminal closed"]
)
def test_ac235_a_stop_in_the_menu_leaves_the_terminal_as_it_was(
    machine: Machine, terminal: Callable[..., Terminal], how: str
) -> None:
    """M5."""
    line = terminal()
    line.wait("esc cancel")
    if how == "esc":
        line.press(ESC)
    elif how == "ctrl+c":
        line.press("\x03")
    elif how == "terminal closed":
        line.hang_up()
    else:
        os.killpg(line.run.pid, getattr(signal, how))
    if how == "terminal closed":
        assert line.run.wait(20) != 0
    else:
        assert line.end(20) == 130, line.shown()
        assert line.restored()
    untouched(machine)


def test_ac228_ctrl_c_sends_no_signal_in_a_menu(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """F74: bash can stand still for good when a signal comes as it begins to wait for a
    program, and a menu does that again and again. That instant is too short to meet on
    purpose; without a signal there is none."""
    line = terminal()

    def ctrl_c() -> bytes:
        return bytes(termios.tcgetattr(line._inside)[6][termios.VINTR])

    line.wait("esc cancel")
    assert ctrl_c()[0] == os.fpathconf(line._inside, "PC_VDISABLE")
    line.press("\x03")
    assert line.end(20) == 130, line.shown()
    assert ctrl_c() == line.before[6][termios.VINTR]
    assert line.restored()


def test_ac235_every_step_is_shown_first_and_esc_goes_back(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """M2."""
    line = terminal()
    line.wait("esc cancel")
    line.press(DOWN, ENTER)
    line.wait("esc back")
    shown = line.shown()
    for words in (
        "Every step, before anything happens",
        "Start the new onex once, to see that it works",
        "Add ~/.local/bin to PATH in ~/.bashrc",
        "Leave my ~/.bashrc as it is",
    ):
        assert words in shown, shown
    line.press(ESC)
    line.until(lambda: "Welcome." in line.shown())
    assert "Every step" not in line.shown()
    untouched(machine)
    line.press(DOWN, ENTER)
    line.until(lambda: "esc back" in line.shown())
    line.press(DOWN, ENTER)
    line.wait("Start onex")
    assert installed(machine) == OLD
    assert not (machine.home / ".bashrc").exists()


def test_ac235_install_then_start_onex_on_the_terminal(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """M6."""
    line = terminal()
    line.wait("esc cancel")
    line.press(ENTER)
    line.wait("esc close")
    assert f"onex {OLD} is installed. It took 0:" in line.said()
    line.press(ENTER)
    assert line.end() == 0, line.shown()
    assert "started on a terminal" in line.shown()
    assert line.restored()
    assert installed(machine) == OLD
    assert "# >>> onex installer >>>" in (machine.home / ".bashrc").read_text()


def test_ac235_ctrl_c_in_the_last_menu_closes_it(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """M15."""
    line = terminal()
    line.wait("esc cancel")
    line.press(ENTER)
    line.wait("esc close")
    line.press("\x03")
    assert line.end() == 0, line.shown()
    assert "Stopped" not in line.said()
    assert "To start: onex" in line.said()
    assert "Open a new terminal first" in line.said()
    assert line.restored()
    assert installed(machine) == OLD


def test_ac235_tab_says_so_when_its_line_cannot_be_written(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """M11: in one plain sentence, and nothing is left."""
    rc = machine.home / ".bashrc"
    rc.write_text("alias ll='ls -l'\n")
    rc.chmod(0o400)
    line = terminal()
    line.wait("esc cancel")
    line.press(ENTER)
    line.wait("Complete commands with tab")
    line.press(DOWN, ENTER)
    assert line.end() == 0, line.shown()
    assert "Tab completion could not be added." in line.said()
    assert "ermission denied" not in line.said()
    assert not list((machine.home / ".onex").glob("completion.*"))
    assert rc.read_text() == "alias ll='ls -l'\n"


def test_ac235_removing_onex_leaves_what_a_person_wrote(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """M16: a startup file that is a link, and one in which the last marked line is gone."""
    have(machine)
    real = machine.home / "dotfiles" / "bashrc"
    real.parent.mkdir()
    marked = "# >>> onex completion >>>\nours\n# <<< onex completion <<<\n"
    real.write_text(f"alias ll='ls -l'\n\n{marked}export A=1\n")
    real.chmod(0o600)
    rc = machine.home / ".bashrc"
    rc.symlink_to(Path("dotfiles") / "bashrc")
    cut = machine.home / ".profile"
    cut.write_text("first\n# >>> onex completion >>>\nlast\n")
    gone = terminal("--uninstall")
    assert gone.end() == 0, gone.shown()
    assert rc.is_symlink()
    assert real.read_text() == "alias ll='ls -l'\nexport A=1\n"
    assert real.stat().st_mode & 0o777 == 0o600
    assert cut.read_text() == "first\n# >>> onex completion >>>\nlast\n"
    assert sorted(path.name for path in real.parent.iterdir()) == ["bashrc"]


def test_ac235_tab_completion_is_one_marked_line_and_goes_with_onex(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """M8."""
    rc = machine.home / ".bashrc"
    rc.write_text("alias ll='ls -l'\n")
    line = terminal()
    line.wait("esc cancel")
    line.press(ENTER)
    line.wait("Complete commands with tab")
    line.press(DOWN, ENTER)
    assert line.end() == 0, line.shown()
    text = rc.read_text()
    assert text.count("# >>> onex completion >>>") == 1
    done = subprocess.run(
        ["/bin/bash", "-c", f'. "{rc}"; complete -p onex'],
        env=machine.env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert "setup login" in done.stdout, done.stderr
    gone = terminal("--uninstall")
    assert gone.end() == 0, gone.shown()
    assert rc.read_text() == "alias ll='ls -l'\n"
    assert not list((machine.home / ".onex").glob("completion.*"))


def test_ac235_an_older_onex_is_offered_the_new_one_and_can_be_kept(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """M7."""
    have(machine)
    publish(machine.index, NEW)
    line = terminal()
    line.wait("esc cancel")
    shown = line.shown()
    assert f"onex {OLD} is on this computer and works. {NEW} is new." in shown, shown
    assert f"Update to {NEW}" in shown
    assert "Remove onex" in shown
    line.press(DOWN, ENTER)
    assert line.end() == 0
    assert f"onex {OLD} still works" in line.shown()
    assert installed(machine) == OLD
    line = terminal()
    line.wait("esc cancel")
    line.press(ENTER)
    line.wait("esc close")
    line.press(ESC)
    assert line.end() == 0, line.shown()
    assert installed(machine) == NEW


def test_ac235_the_same_onex_is_removed_only_after_being_asked_again(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """M7."""
    have(machine)
    line = terminal()
    line.wait("esc close")
    shown = line.shown()
    for words in (
        "It is the newest version.",
        "Start onex",
        "Repair it",
        "Remove onex",
        "Close",
    ):
        assert words in shown, shown
    line.press(DOWN, DOWN, ENTER)
    line.wait("Keep it")
    line.press(ENTER)
    assert line.end() == 0, line.shown()
    assert installed(machine) == OLD
    line = terminal()
    line.wait("esc close")
    line.press(DOWN, DOWN, ENTER)
    line.wait("Keep it")
    line.press(DOWN, ENTER)
    assert line.end() == 0, line.shown()
    assert installed(machine) == "no onex"


def test_ac235_keys_that_arrive_together_are_each_answered(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """M7: a slow computer hands the menu several keys in one read."""
    have(machine)
    line = terminal()
    line.wait("esc close")
    line.press(DOWN + DOWN + ENTER)
    line.wait("Keep it", 20)
    line.press(DOWN + ENTER)
    assert line.end() == 0, line.shown()
    assert installed(machine) == "no onex"


def test_ac235_repair_loads_the_same_version_again(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """M7."""
    have(machine)
    (part,) = machine.live.glob("lib/python*/site-packages/omnimarket/large.bin")
    part.unlink()
    line = terminal()
    line.wait("Repair it")
    line.press(DOWN, ENTER)
    line.wait("is installed. It took")
    line.press(ESC)
    assert line.end() == 0, line.shown()
    assert part.is_file()


def test_ac236_a_newer_onex_is_not_replaced_without_being_asked(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """M7."""
    publish(machine.index, NEW)
    have(machine, NEW)
    line = terminal("-y", "--version", OLD)
    assert line.end() == 0, line.shown()
    assert f"onex {NEW} is newer than {OLD}, so nothing was changed." in line.said()
    assert installed(machine) == NEW
    line = terminal("--version", OLD)
    line.wait("esc close")
    assert f"newer than {OLD}" in line.shown()
    line.press(ENTER)
    assert line.end() == 0, line.shown()
    assert installed(machine) == NEW
    line = terminal("--version", OLD)
    line.wait("Go back to")
    line.press(DOWN, ENTER)
    line.wait("is installed. It took")
    line.press(ESC)
    assert line.end() == 0, line.shown()
    assert installed(machine) == OLD


def _stub(machine: Machine, name: str, does: str) -> None:
    """A program of the system that answers as another computer's does."""
    stub = machine.path / name
    stub.write_text(f"#!/bin/sh\n{does}\n")
    stub.chmod(0o755)


def test_planted_installer_abort_prints_log(
    machine: Machine,
    terminal: Callable[..., Terminal],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A uv that aborts in "tool list" leaves its error in the log that is printed."""
    have(machine)
    publish(machine.index, NEW)
    stub = machine.path / "uv"
    real = shlex.quote(str(stub.resolve()))
    stub.unlink()
    _stub(
        machine,
        "uv",
        'if [ "$1 $2" = "tool list" ]; then\n'
        "    echo 'planted abort of uv tool list' >&2\n"
        "    exit 134\n"
        "fi\n"
        f'exec {real} "$@"',
    )
    line = terminal("-y")
    assert line.end() == 134, line.shown()
    line.shown()
    assert "planted abort of uv tool list" in capsys.readouterr().out


def _as_root(machine: Machine) -> None:
    _stub(machine, "id", "echo 0")


@pytest.mark.parametrize("args", [(), ("-y",)], ids=["asked", "-y"])
def test_ac236_sudo_is_refused_before_anything(
    machine: Machine, terminal: Callable[..., Terminal], args: tuple[str, ...]
) -> None:
    """M9."""
    _as_root(machine)
    line = terminal(*args, SUDO_USER="someone")
    assert line.end(30) == 1, line.shown()
    assert "without sudo" in line.said()
    assert machine.index.asked == []
    untouched(machine)


def test_ac236_root_without_sudo_installs(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """M9: a container."""
    _as_root(machine)
    line = terminal("-y")
    assert line.end() == 0, line.shown()
    assert installed(machine) == OLD


@pytest.mark.parametrize(
    ("args", "system", "cpu", "libc", "words"),
    [
        ((), "Linux", "x86_64", "musl libc (x86_64)", "musl-based Linux"),
        (("-y",), "Linux", "riscv64", "ldd (GNU libc) 2.39", "Linux CPU 'riscv64'"),
        ((), "Darwin", "x86_64", "", "Intel Macs are not supported yet"),
        (("-y",), "MINGW64_NT-10.0", "x86_64", "", "Windows is not supported yet"),
    ],
    ids=["musl", "another CPU -y", "Intel Mac", "Windows -y"],
)
def test_ac236_a_system_that_is_not_supported_is_said_before_anything(
    machine: Machine,
    terminal: Callable[..., Terminal],
    args: tuple[str, ...],
    system: str,
    cpu: str,
    libc: str,
    words: str,
) -> None:
    """M14."""
    _stub(machine, "uname", f"case $1 in -s) echo {system};; *) echo {cpu};; esac")
    _stub(machine, "ldd", f"echo '{libc}'")
    _stub(machine, "sysctl", "echo 0")
    line = terminal(*args)
    assert line.end(30) == 1, line.shown()
    assert words in line.said(), line.shown()
    assert "Ubuntu" in line.said() or "Supported: " in line.said(), line.shown()
    assert machine.index.asked == []
    assert not machine.live.exists()
    assert not (machine.home / ".bashrc").exists()
    kept = [one.name for one in (machine.home / ".onex").iterdir()]
    assert kept == ["install.log"], "it is what a person sends when they ask for help"


def _other_onex(machine: Machine) -> Path:
    other = machine.root / "other" / "onex"
    other.parent.mkdir()
    other.write_text("#!/bin/sh\necho onex 0.0.6\n")
    other.chmod(0o755)
    machine.env["PATH"] = f"{other.parent}:{machine.env['PATH']}:{machine.launchers}"
    return other


def test_ac236_another_onex_first_in_path_is_named_and_can_be_overtaken(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """M10."""
    other = _other_onex(machine)
    line = terminal()
    line.wait("Another onex comes first")
    line.wait("esc cancel")
    assert str(other) in line.shown().replace("\n", "").replace(" /", "/")
    untouched(machine)
    line.press(ENTER)
    line.wait("esc close")
    line.press(ESC)
    assert line.end() == 0, line.shown()
    assert installed(machine) == OLD
    rc = (machine.home / ".bashrc").read_text()
    assert f'export PATH="{machine.launchers}:$PATH"' in rc


def test_ac236_another_onex_can_be_left_in_front(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """M10."""
    _other_onex(machine)
    line = terminal()
    line.wait("esc cancel")
    line.press(DOWN, ENTER)
    line.wait("esc close")
    line.press(ESC)
    assert line.end() == 0, line.shown()
    assert installed(machine) == OLD
    assert not (machine.home / ".bashrc").exists()


@pytest.mark.parametrize(
    "folder",
    [
        ".local/bin",
        ".local/share",
        ".local/share/uv/tools",
        ".local/share/uv/tools/.lock",
        ".onex",
    ],
)
def test_ac236_a_folder_that_cannot_be_written_is_seen_before_loading(
    machine: Machine, terminal: Callable[..., Terminal], folder: str
) -> None:
    """M11."""
    if os.geteuid() == 0:
        pytest.skip("root may write everywhere")
    place = machine.home / folder
    if place.name == ".lock":  # of root, after an installation with sudo
        place.parent.mkdir(parents=True)
        place.touch()
    else:
        place.mkdir(parents=True)
    place.chmod(0o500)
    try:
        line = terminal("-y")
        assert line.end(30) == 1, line.shown()
    finally:
        place.chmod(0o755)
    assert f"could not write to ~/{folder}" in line.said(), line.shown()
    assert not [one for one in machine.index.asked if "omnimarket" in one]


class _Https(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        return None


@pytest.fixture
def own_certificate(tmp_path: Path) -> Iterator[str]:
    """An index whose certificate nobody knows, as behind a company proxy."""
    openssl = shutil.which("openssl")
    if openssl is None:
        pytest.skip("this test needs openssl")
    key, certificate = tmp_path / "key.pem", tmp_path / "certificate.pem"
    subprocess.run(
        [openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(certificate)],
        check=True,
        capture_output=True,
    )  # fmt: skip
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Https)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certificate, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"https://localhost:{server.server_address[1]}/pypi"
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize(
    ("env", "words"),
    [
        ({"ONEX_INSTALL_INDEX_URL": "http://127.0.0.1:9/pypi"}, "does not answer"),
        (
            {
                "ONEX_INSTALL_INDEX_URL": "https://pypi.invalid/pypi",
                "HTTPS_PROXY": "http://127.0.0.1:9",
            },
            "proxy",
        ),
    ],
    ids=["no internet", "proxy"],
)
def test_ac236_no_way_to_the_index_is_said_in_one_sentence(
    machine: Machine,
    terminal: Callable[..., Terminal],
    env: dict[str, str],
    words: str,
) -> None:
    """M12."""
    line = terminal("-y", **env)
    assert line.end(90) == 1, line.shown()
    assert words in line.said(), line.shown()
    assert "Nothing was changed." in line.said()
    assert not machine.live.exists()


def test_ac236_a_certificate_that_is_not_known_is_named(
    machine: Machine, terminal: Callable[..., Terminal], own_certificate: str
) -> None:
    """M12."""
    line = terminal("-y", ONEX_INSTALL_INDEX_URL=own_certificate)
    assert line.end(60) == 1, line.shown()
    assert "certificate" in line.said()
    assert "SSL_CERT_FILE" in line.said()
    assert not machine.live.exists()


def test_ac236_the_index_that_does_not_answer_can_be_tried_again(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """M12: the picture "offline"."""
    machine.index.gone = True
    line = terminal()
    line.wait("Try again")
    assert "Show the details" in line.shown()
    machine.index.gone = False
    line.press(ENTER)
    line.wait("Welcome.")
    untouched(machine)


def test_ac236_a_long_sentence_ends_its_rows_between_two_words(
    machine: Machine, terminal: Callable[..., Terminal], own_certificate: str
) -> None:
    """M13, in the narrowest window that has a menu."""
    line = terminal(width=60, ONEX_INSTALL_INDEX_URL=own_certificate)
    line.wait("Try again")
    said = " ".join(line.shown().split())
    for sentence in (
        "Your network uses a certificate that this computer does not know.",
        "Set SSL_CERT_FILE to the file with your company's certificate, then try again.",
    ):
        assert sentence in said, line.shown()


def test_ac235_a_window_that_gets_narrow_shows_one_menu(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """M13."""
    line = terminal()
    line.wait("esc cancel")
    line.resize(48)
    time.sleep(0.5)
    line.press(DOWN, UP, DOWN)
    time.sleep(0.5)
    shown = line.shown()
    assert shown.count("Show every step first") == 1, shown
    assert shown.count("Welcome.") == 1, shown
    assert "\u276f Show every step first" in shown, shown
