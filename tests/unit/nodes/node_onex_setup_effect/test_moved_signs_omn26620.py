# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What each sign and sentence that moved to tui_design.yaml draws (OMN-26620 AC8).

The expected texts were read from the code before the move. Failure modes:
- MS1: a place reads the wrong value of the design file, so a person sees another sign
- MS2: a name with a brace in it breaks a moved sentence, or is filled in itself
- MS3: the box of a tab loses or swaps a corner
- MS4: the bar of onex update is drawn with other cells, or with signs that a plain
  terminal cannot draw
"""

from __future__ import annotations

import io
import json
import sys

import pytest
from textual.app import App, ComposeResult

from omnimarket.handlers.cli_failure import say
from omnimarket.models.onex_update import ModelOnexUpdateStep
from omnimarket.nodes.node_onex_setup_effect import (
    cli_config_page,
    cli_feedback,
    cli_model_page,
    cli_model_table,
    cli_shell,
    cli_toggle,
    cli_workflow,
)
from omnimarket.nodes.node_onex_update_effect import cli as update_cli

pytestmark = pytest.mark.unit


def test_the_pages_draw_the_same_signs() -> None:
    """MS1."""
    ready = cli_config_page.GivenModel("a/b", "ready")
    assert cli_config_page.model_state(ready) == ("●", "config_ready", "success")
    keys = ("or-test-aaaaaaaaaaaaaa1b2", "short-key", "abcdefghijklmnopqrstuvwxyz")
    assert [cli_config_page.key_hint(key) for key in keys] == [
        "or-test-…a1b2",
        "…",
        "…wxyz",
    ]
    long = "http://a.example.test:8000/v1/chat/completions a·b·c,d.e fgh"
    assert cli_model_page.fold(long, 20) == [
        "http://a.example.",
        "test:8000/v1/chat/",
        "completions",
        "a·b·c,d.e fgh",
    ]
    assert cli_model_page.fold("aaaaaaaa·bbbbbbbb", 10) == ["aaaaaaaa·", "bbbbbbbb"]
    assert (cli_toggle.ROUND, cli_toggle.SQUARE) == (("\ue0b6", "\ue0b4"), ("▐", "▌"))
    keycaps = cli_model_table.keycaps("Enter choose · Tab next · Esc close").plain
    assert " ".join(keycaps.split()) == "Enter choose Tab next Esc close"
    assert cli_feedback._clean("a;b\x1b]" + "x" * 50, 10) == "a,b ]xxxx…"


@pytest.mark.parametrize("name", ["KAFKA_BROKERS", "X{y}", "{where}", "{0}"])
def test_a_shell_conflict_reads_as_before(name: str) -> None:
    """MS1, MS2."""

    def line(**conflict: object) -> str:
        shown = cli_workflow.shell_conflict_lines(json.dumps([conflict]))
        assert shown is not None
        return shown[0]

    profile = {"kind": "profile", "location": ".bashrc", "name": name}
    assert line(**profile, line=2, recoverable=True) == (
        f".bashrc line 2: {name} is set by this profile line; "
        "--set-aside preserves and disables it when setup runs again."
    )
    assert line(**profile, line=None, recoverable=False) == (
        f".bashrc: {name} is set by this profile line; resolve it by hand."
    )
    here = "current environment"
    assert line(kind="environment", location=here, name=name) == (
        f"{here}: {name} is inherited from the {here}; resolve it by hand."
    )


def test_the_cloud_and_metering_sentences_read_as_before() -> None:
    """MS1, MS2."""
    assert say("cloud_key_file_empty", path="/k{0}") == (
        "/k{0} is empty — it must contain the onxk_ API key."
    )
    ended = say("cloud_run_ended", run="r1", status="failed", code=" (x)", detail="{a}")
    assert ended == (
        "delegation r1 reached terminal status 'failed' (x) — {a} The receipt above "
        "records what the platform did; it was NOT retried."
    )
    title = say("metering_title", window="all")
    assert title == "Local delegation metering — window all"
    assert say("metering_no_baseline") == (
        "  baseline           BASELINE_UNRESOLVED — the baseline model is not in the pricing manifest, "
        "so no savings figure is computed"
    )


async def test_a_tab_is_drawn_in_its_round_box() -> None:
    """MS3."""

    class OneRow(App[None]):
        def compose(self) -> ComposeResult:
            yield cli_shell.TabBar("model", lambda: ("me", "success"), lambda _: None)

    app = OneRow()
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        top, middle, low = (
            strip.text.strip() for strip in app.screen._compositor.render_strips()[:3]
        )
    assert top.split()[0] == "╭" + "─" * 12 + "╮"
    assert (middle[0], middle[13]) == ("│", "│")
    assert low.split()[0] == "╰" + "─" * 12 + "╯"


def test_what_stands_beside_the_update_bar_reads_as_before() -> None:
    """MS1."""
    step = ModelOnexUpdateStep(
        percent=64,
        doing="Downloading",
        seconds=9,
        there=21_400_000,
        everything=33_000_000,
        speed=4_100_000.0,
        left=2.9,
    )
    longest = next(update_cli._beside(step))
    assert longest == "21 of 33 MB  ·  4.1 MB/s  ·  3 seconds left"


@pytest.mark.parametrize(
    ("encoding", "no_colour", "drawn"),
    [
        ("utf-8", True, "■■■■■■■■■■■･･････････"),
        ("utf-8", False, "■■■■■■■■■■"),
        ("ascii", True, "###########----------"),
    ],
)
def test_the_update_bar_is_drawn_with_the_same_cells(
    encoding: str, no_colour: bool, drawn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MS4."""

    kind = type(
        "Terminal", (io.StringIO,), {"encoding": encoding, "isatty": lambda _: True}
    )
    out = kind()
    monkeypatch.setenv("TERM", "xterm-256color")
    if no_colour:
        monkeypatch.setenv("NO_COLOR", "1")
    else:
        monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(sys, "stdout", out)
    update_cli.ProgressBar(numbers=True)(55)
    assert drawn in out.getvalue()
