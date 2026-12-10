# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The update bar on a TERM=dumb terminal (OMN-25070 0.0.4, B2).

Failure mode caught: a real terminal whose TERM is dumb still got a carriage
return and colour codes from the bar, because the bar asked only isatty and CI.
"""

from __future__ import annotations

import os
import pty
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TextIO

import pytest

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


def _drawn(term: str, monkeypatch: pytest.MonkeyPatch) -> str:
    with _terminal(monkeypatch, term) as (stream, master):
        assert stream.isatty()
        bar = update_cli.ProgressBar()
        for percent in (10, 50, 100):
            bar(percent)
        bar.end(finished=True)
        stream.flush()
        return os.read(master, 65536).decode(errors="replace")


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
