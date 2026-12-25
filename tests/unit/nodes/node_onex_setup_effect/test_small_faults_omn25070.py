"""OMN-25070: small faults found by the reviews of 2026-12-01.

F1  switching Claude Code on while the models are read says none exist.
F2  "Connected" is claimed when the hook was never read.
F3  an error line's or a copied answer's control characters reach the terminal.
F4  a sign-in node that cannot be loaded crashes the screen that asks it.
F5  `onex settings --environment X get` ignores the environment.
"""

from __future__ import annotations

import json

import click
import pytest
from click.testing import CliRunner

from omnimarket.handlers.settings.settings_cli import settings_group
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect import tabs_redesign_support as sup
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _Runner

pytestmark = pytest.mark.unit


class _Said:
    """A delegation screen's own state, without a terminal."""

    def __init__(self, hook: str | None, reading: bool, entries: list[str]) -> None:
        self._claude_state, self._switching, self._saved = "ready", False, "hook"
        self._claude_fix = ""  # as DelegationScreen.__init__ sets it
        self._enabled, self.reading, self._busy = True, reading, False
        self._hooks = {} if hook is None else {"prompt_hook": hook}
        # AC86 reads the saved status for each model.
        self._selection = cli_tui.ModelTuiSelection(
            entries=tuple(
                sup.entry(name, context=None, price_in="0", price_out="0")
                for name in entries
            )
        )
        self.notes: list[str] = []

    def any_on(self) -> bool:
        return True

    def _boxes(self) -> dict[str, bool]:
        return {"prompt_hook": False}

    # AC100 removed the separate mixed-state repair from this switch.
    def _hook_problem(self, key: str) -> bool:
        return cli_tui.DelegationScreen._hook_problem(self, key)  # same rule

    def _show_ready(self) -> None:
        return None

    def _note(self, text: str, *_: object) -> None:
        self.notes.append(text)


def test_f1_while_the_models_are_read_none_is_not_said() -> None:
    said = _Said("installed", True, [])
    cli_tui.DelegationScreen._flip_claude(said)
    assert said.notes == [tui_design().delegation.state_reading]


def test_f1_control_once_read_none_is_said() -> None:
    said = _Said("installed", False, [])
    cli_tui.DelegationScreen._flip_claude(said)
    # Amended 2026-12-06 (OMN-26620, operator report and screen review R1: one plain sentence, the switch agrees) (R1-05)
    assert said.notes == [tui_design().words["delegation_add_model_first"]]


@pytest.mark.parametrize(
    ("hook", "reading", "found"),
    [
        # A read, installed hook needs no line: the panel says enabled.
        ("installed", False, None),
        (None, False, "claude_state_unread"),
        ("unknown", False, "claude_state_unread"),
        (None, True, None),
    ],
)
def test_f2_connected_needs_a_hook_that_was_read(
    hook: str | None, reading: bool, found: str | None
) -> None:
    words = cli_tui.DelegationScreen._ready_words(_Said(hook, reading, ["m"]))
    assert (words[0] if words else None) == found


@pytest.mark.parametrize("bad", ["\x1b", "\x9b"], ids=ascii)
async def test_f3_an_error_line_sends_no_control_character(bad: str) -> None:
    app = sup.app(_Runner([], captured="", code=1, errors=f"it{bad}[2J broke\n"))
    async with app.run_test(size=(140, 40)) as pilot:
        await sup.settle(pilot)
        pane = app.query_one("#output", cli_tui.OutputPane)
        pane.clear()
        await app._delegate("hi")
        await sup.settle(pilot)
        copied = "\n".join(block.plain for block in pane.blocks)
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 1): the CLI's own text no
    # longer reaches the screen; the plain sentence does, with no control
    # character (AC113).
    assert "The task did not run" in copied
    assert bad not in copied


async def test_f3_a_copied_answer_has_no_control_character() -> None:
    document = {"run_id": "r", "result": {"model_name": "m", "response": "a\x1b[2Jb"}}
    app = sup.app(_Runner([], captured=json.dumps(document) + "\n"))
    async with app.run_test(size=(140, 40)) as pilot:
        await sup.settle(pilot)
        pane = app.query_one("#output", cli_tui.OutputPane)
        pane.clear()
        await app._delegate("hi")
        await sup.settle(pilot)
        copied = "\n".join(block.plain for block in pane.blocks)
    assert "a[2Jb" in copied
    assert "\x1b" not in copied


def test_f4_a_sign_in_node_that_cannot_load_does_not_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(_name: str) -> object:
        raise ImportError("planted")

    monkeypatch.undo()
    monkeypatch.setattr(cli_tui, "_lazy", broken)
    # Amendment 8: a rule that cannot be read asks for a sign-in, never skips it.
    assert cli_tui.sign_in_required() is True


@pytest.mark.parametrize("sub", ["get", "list", "set", "seed"])
def test_f5_an_environment_with_a_subcommand_is_refused(sub: str) -> None:
    result = CliRunner().invoke(settings_group, ["--environment", "dev", sub])
    assert result.exit_code == 2, result.output
    assert "--environment" in result.output
    assert isinstance(settings_group, click.Group)


def test_f5_control_a_subcommand_alone_is_not_refused() -> None:
    result = CliRunner().invoke(settings_group, ["get"])
    assert "--environment" not in result.output


@pytest.mark.parametrize("code", [*range(0x202A, 0x202F), *range(0x2066, 0x206A)])
def test_a_direction_override_never_reaches_the_screen(code: int) -> None:
    """One of these can show a command in an order other than the one it runs in."""
    from omnimarket.nodes.node_onex_setup_effect import cli_tui as tui

    assert tui._printable(f"rm {chr(code)}abc") == "rm abc"


@pytest.mark.parametrize(
    "text",
    [
        "\U0001f468‍\U0001f469‍\U0001f467",
        "مرحبا",
        "نمی‌خواهم",
        "a‎b‏c",
        "café\n\tx",
    ],
)
def test_ordinary_text_keeps_every_character(text: str) -> None:
    from omnimarket.nodes.node_onex_setup_effect import cli_tui as tui

    assert tui._printable(text) == text
