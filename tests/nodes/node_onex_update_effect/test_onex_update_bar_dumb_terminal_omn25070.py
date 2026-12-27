# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The update bar on a TERM=dumb terminal (OMN-25070 0.0.4, B2).

Failure mode caught: a real terminal whose TERM is dumb still got a carriage
return and colour codes from the bar, because the bar asked only isatty and CI.
"""

from __future__ import annotations

import os
import pty
import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TextIO

import pytest

from omnimarket.models.onex_update import ModelOnexUpdateStep
from omnimarket.nodes.node_onex_update_effect import cli as update_cli

pytestmark = pytest.mark.unit


@contextmanager
def _terminal(
    monkeypatch: pytest.MonkeyPatch, term: str
) -> Iterator[tuple[TextIO, int]]:
    master, slave = pty.openpty()
    stream = os.fdopen(slave, "w", encoding="utf-8")
    monkeypatch.setattr("sys.stdout", stream)
    monkeypatch.setenv("TERM", term)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    try:
        yield stream, master
    finally:
        monkeypatch.undo()
        stream.close()


def _all(stream: TextIO, master: int) -> str:
    """Everything that was drawn. One read may give a part of it, on a busy computer."""
    stream.write("\0")
    stream.flush()
    drawn = b""
    while not drawn.endswith(b"\0"):
        drawn += os.read(master, 65536)
    return drawn[:-1].decode()


def _drawn(term: str, monkeypatch: pytest.MonkeyPatch) -> str:
    with _terminal(monkeypatch, term) as (stream, master):
        assert stream.isatty()
        bar = update_cli.ProgressBar()
        for percent in (10, 50, 100):
            bar(percent)
        bar.end(finished=True)
        return _all(stream, master)


def test_a_dumb_terminal_gets_no_carriage_return_and_no_escape_codes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drawn = _drawn("dumb", monkeypatch)
    assert "100%" in drawn
    assert "\x1b" not in drawn
    assert drawn.replace("\r\n", "\n").count("\r") == 0


def test_a_real_terminal_still_redraws_in_place_in_colour(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drawn = _drawn("xterm-256color", monkeypatch)
    assert "\r" in drawn.replace("\r\n", "\n")
    assert "\x1b" in drawn


def test_ac228_the_step_and_the_time_stand_on_the_bars_own_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OMN-26620 AC228. Failure modes: the text is wider than the window, so each second
    draws one more line; a shorter text leaves the end of a longer one; the bar moves back."""
    monkeypatch.setenv("COLUMNS", "68")
    long = "Downloading, 4 of 31 large files"
    steps = (
        ModelOnexUpdateStep(percent=5, doing="Reading the package list", seconds=59),
        ModelOnexUpdateStep(percent=40, doing=long, seconds=71, note="It takes long."),
        ModelOnexUpdateStep(percent=31, doing="Checking", seconds=72),
    )
    with _terminal(monkeypatch, "xterm-256color") as (stream, master):
        bar = update_cli.ProgressBar()
        for step in steps:
            bar.show(step)
        bar.end(finished=False)
        drawn = _all(stream, master)
    plain = re.sub(r"\x1b\[[0-9;]*m", "", drawn).replace("\r\n", "\n")
    cells = "■" * 30
    assert plain.split("\r")[1:] == [
        f"{cells}   5% Reading the package list, 0:59\x1b[K",
        "\x1b[KIt takes long.\n",
        f"{cells}  40% 1:11\x1b[K",
        f"{cells}  40% Checking, 1:12\x1b[K\n",
    ]
