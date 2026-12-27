# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How much ``onex update`` still loads, how fast and for how long (OMN-26620 AC231).

The real command with the real uv in a terminal, and a package index on this computer that is
as slow as a person's connection.

Failure modes, listed before the code:
  N1  a person sees a percentage only: not how much there is to load, how much of it is
      here, how fast it comes and how long it still takes.
  N2  the line is longer than the terminal, so each redraw leaves the one before on the screen.
  N3  a speed or a time is said before it can be known, or "0.0 MB/s" and an endless time when
      nothing arrives.
  N4  what an earlier try has loaded already is counted as still to come.
"""

from __future__ import annotations

import fcntl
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
from collections.abc import Callable

import pytest

from omnimarket.models.onex_update import ModelOnexUpdateStep
from omnimarket.nodes.node_onex_update_effect.cli import ProgressBar
from tests.e2e.test_onex_update_exact_parts_omn26620_a34 import (
    _CHANGED,
    _LARGE,
    _publish,
    machine,
)
from tests.e2e.test_onex_update_keeps_onex_omn26620_e2e import _UPDATE, NEW, Machine

__all__ = ["machine", "pytestmark"]

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(300)]

_CONTROL = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_ARRIVED = re.compile(r"(\d\.\d) of (\d\.\d) MB")


@pytest.fixture
def slow(machine: Machine) -> Machine:
    """A computer whose connection brings a megabyte a second."""
    machine.env.pop("UV_DEFAULT_INDEX", None)
    _publish(machine.index, NEW)
    machine.index.sent.clear()
    machine.index.rate = 700_000
    return machine


def _in_a_terminal(
    machine: Machine, columns: int, enough: Callable[[], bool] = lambda: False
) -> str:
    """All that onex update draws in a terminal this wide, or until it was enough."""
    screen, inside = pty.openpty()
    fcntl.ioctl(inside, termios.TIOCSWINSZ, struct.pack("HHHH", 30, columns, 0, 0))
    run = subprocess.Popen(
        [
            *(sys.executable, "-c", _UPDATE, str(machine.live)),
            f"{machine.index.url}/pypi",
        ],
        env={**machine.env, "TERM": "xterm-256color"},
        stdin=inside,
        stdout=inside,
        stderr=inside,
        start_new_session=True,
    )
    os.close(inside)
    drawn, until = b"", time.monotonic() + 90
    while time.monotonic() < until:
        if select.select([screen], [], [], 0.1)[0]:
            try:
                drawn += os.read(screen, 65536)
            except OSError:  # Linux says so when the last program has left
                break
        elif run.poll() is not None:
            break
        if enough():
            run.send_signal(signal.SIGINT)
            enough = bool  # once: bool() is False
    os.close(screen)
    run.wait(30)
    return _CONTROL.sub("", drawn.decode("utf-8", "ignore"))


@pytest.mark.parametrize("columns", [100, 80, 60, 50])
def test_ac231_a_terminal_shows_how_much_how_fast_and_how_long(
    slow: Machine, columns: int
) -> None:
    """N1, N2."""
    drawn = _in_a_terminal(slow, columns)
    assert slow.onex() == f"onex {NEW}", drawn
    assert "2.0 MB to load." in drawn, "nobody has measured this connection yet"
    bars = [line for line in re.split(r"[\r\n]", drawn) if "■" in line]
    assert max(map(len, bars)) < columns, max(bars, key=len)
    arrived = [tuple(map(float, found)) for found in _ARRIVED.findall(drawn)]
    assert arrived == sorted(arrived)
    assert arrived[-1] == (2.0, 2.0)
    assert len({there for there, _ in arrived}) > 3
    if columns >= 80:
        assert re.search(r"\d of 2\.0 MB  ·  0\.\d MB/s  ·  \d+ seconds? left", drawn)


def test_ac231_what_is_here_already_is_not_counted_again(slow: Machine) -> None:
    """N4: the first try is stopped in the middle."""
    half = slow.home / ".onex" / "parts" / f"{_CHANGED}.part"
    _in_a_terminal(
        slow, 100, lambda: half.exists() and half.stat().st_size > _LARGE // 2
    )
    rest = (_LARGE - half.stat().st_size) / 1_000_000
    drawn = _in_a_terminal(slow, 100)
    (said,) = re.findall(r"(\d\.\d) MB to load", drawn)
    assert float(said) == pytest.approx(rest, abs=0.11)
    first = _ARRIVED.search(drawn)
    assert first
    assert float(first[1]) >= 1.0
    assert slow.onex() == f"onex {NEW}"


@pytest.mark.parametrize(
    ("speed", "left", "says"),
    [
        (None, None, "21 of 33 MB"),
        (4_100_000.0, None, "21 of 33 MB  ·  4.1 MB/s"),
        (4_100_000.0, 2.9, "21 of 33 MB  ·  4.1 MB/s  ·  3 seconds left"),
        (52_000.0, 1140.0, "21 of 33 MB  ·  52 KB/s  ·  about 19 minutes left"),
        (0.0, None, "21 of 33 MB  ·  nothing arrives right now"),
    ],
)
def test_ac231_only_what_is_known_is_said(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    speed: float | None,
    left: float | None,
    says: str,
) -> None:
    """N3, in the terminal that most people have."""
    monkeypatch.setenv("COLUMNS", "80")
    bar = ProgressBar(numbers=True)
    bar._live = True
    bar.show(
        ModelOnexUpdateStep(
            percent=64,
            doing="Downloading",
            seconds=9,
            there=21_400_000,
            everything=33_000_000,
            speed=speed,
            left=left,
        )
    )
    drawn = _CONTROL.sub("", capsys.readouterr().out)
    assert drawn.partition("% ")[2] == says
