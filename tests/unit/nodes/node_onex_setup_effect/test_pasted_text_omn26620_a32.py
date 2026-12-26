# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pasting several lines into a task (OMN-26620 AC207).

The prompt is one line, and of a pasted text it kept the first line and said nothing.

Failure modes, listed before the code:

P1  only the first line is kept, or the text fills the prompt
P2  the prompt shows the text as pasted, and the model gets the mark alone
P3  two texts of the same length get one name, or the same text gets two
P4  a text that was taken out again goes along, or half of its mark stays behind
P5  line ends of Windows, an empty line first, or one line with its line end
P6  the text goes into the arguments of a program, which every account here can list, or
    is kept in the history
P7  a text that is too large is cut, or the task is sent without it
P8  the follow-up names the mark and the model does not know the text
P9  the next task takes the text along though it does not name it
P10 a field of a page, for a key or an address, gets a mark instead of its line
P11 one line of a hundred thousand letters: the program cannot be started
P12 a paste overtakes the keys typed before it: it stands in the middle of the words, a
    key pasted right after Enter goes to the page below, or into the task
"""

from __future__ import annotations

import pytest
from textual import events
from textual.pilot import Pilot
from textual.widgets import Input

from omnimarket.handlers.task_context import Exchange, Passage, TaskContext
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import ProvidersScreen
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    command,
    offline,
    screen_text,
    settle,
    start,
    until,
)
from tests.unit.nodes.node_onex_setup_effect.test_conversation_omn26620_a30 import (
    _app,
    _Models,
    models,
)
from tests.unit.nodes.node_onex_setup_effect.test_provider_add_window_omn26620 import (
    _app as _add_window,
)
from tests.unit.nodes.node_onex_setup_effect.test_provider_add_window_omn26620 import (
    _enter,
)

pytestmark = pytest.mark.unit

__all__ = ["models", "offline", "pytestmark"]

CODE = """def add(a, b):
    # a marker word: quokkaberry
    return a + b

print(add(1, 2))"""
OTHER = CODE.replace("quokkaberry", "fennelwick")
FIVE, SECOND = "[pasted 5 lines]", "[pasted 5 lines #2]"


def _prompt(pilot: Pilot[int]) -> Input:
    return pilot.app.screen.query_one("#prompt", Input)


async def _paste(pilot: Pilot[int], text: str) -> str:
    """Paste ``text`` where the cursor is, as the terminal does; what the prompt holds."""
    _prompt(pilot).focus()
    await pilot.pause()
    pilot.app.post_message(events.Paste(text))
    await settle(pilot, 4)
    return _prompt(pilot).value


async def _type(pilot: Pilot[int], text: str) -> None:
    _prompt(pilot).insert_text_at_cursor(text)
    await settle(pilot, 2)


async def _send(pilot: Pilot[int], models: _Models) -> tuple[str, TaskContext | None]:
    """Send what the prompt holds; the task, and what went along with it."""
    before = len(models.sent)
    await pilot.press("enter")
    assert await until(pilot, lambda: len(models.sent) > before), screen_text(pilot.app)
    await settle(pilot, 8)
    _, task, along = models.sent[-1]
    assert along is None or isinstance(along, TaskContext)
    return task, along


@pytest.mark.parametrize("end", ["\n", "\r\n", "\r"], ids=["unix", "windows", "mac"])
async def test_ac207_five_lines_stand_as_one_mark_and_go_along_whole(
    models: _Models, end: str
) -> None:
    """P1, P2, P5, P6."""
    async with _app(models).run_test(size=(80, 24)) as pilot:
        await settle(pilot, 8)
        await _type(pilot, "Explain ")
        assert await _paste(pilot, CODE.replace("\n", end)) == f"Explain {FIVE}"
        task, along = await _send(pilot, models)
        assert task == f"Explain {FIVE}"
        assert along == TaskContext(texts=(Passage(CODE, FIVE),))
        assert FIVE in screen_text(pilot.app)
        assert "quokkaberry" not in screen_text(pilot.app)


async def test_ac207_two_texts_have_two_names_and_the_same_text_has_one(
    models: _Models,
) -> None:
    """P3: and they go along in the order in which they stand."""
    async with _app(models).run_test(size=(100, 30)) as pilot:
        await settle(pilot, 8)
        await _paste(pilot, OTHER)
        _prompt(pilot).value = ""
        await _type(pilot, "Compare ")
        await _paste(pilot, CODE)
        await _type(pilot, " with ")
        await _paste(pilot, OTHER)
        await _type(pilot, " and ")
        said = await _paste(pilot, CODE)
        assert said == f"Compare {SECOND} with {FIVE} and {SECOND}"
        _, along = await _send(pilot, models)
        assert along == TaskContext(
            texts=(Passage(CODE, SECOND), Passage(OTHER, FIVE)),
        )


@pytest.mark.parametrize("key", ["backspace", "ctrl+w"])
async def test_ac207_a_text_is_taken_out_with_one_key(
    models: _Models, key: str
) -> None:
    """P4: the other one stays, and goes along alone."""
    async with _app(models).run_test(size=(100, 30)) as pilot:
        await settle(pilot, 8)
        await _type(pilot, "Explain ")
        await _paste(pilot, CODE)
        await _paste(pilot, OTHER)
        await pilot.press(key)
        await settle(pilot, 2)
        assert _prompt(pilot).value == f"Explain {FIVE}"
        _, along = await _send(pilot, models)
        assert along == TaskContext(texts=(Passage(CODE, FIVE),))


async def test_ac207_delete_in_front_of_a_text_takes_it_out(models: _Models) -> None:
    """P4."""
    async with _app(models).run_test(size=(100, 30)) as pilot:
        await settle(pilot, 8)
        await _paste(pilot, CODE)
        await _type(pilot, " is what I have")
        await pilot.press("home", "delete")
        await settle(pilot, 2)
        assert _prompt(pilot).value == " is what I have"
        _, along = await _send(pilot, models)
        assert along is None


async def test_ac207_a_mark_that_was_changed_is_only_words(models: _Models) -> None:
    """P4, P9: and a later task does not take the text along either."""
    async with _app(models).run_test(size=(100, 30)) as pilot:
        await settle(pilot, 8)
        await _type(pilot, "Explain ")
        await _paste(pilot, CODE)
        await pilot.press("left", "backspace")
        await settle(pilot, 2)
        assert _prompt(pilot).value == "Explain [pasted 5 line]"
        _, along = await _send(pilot, models)
        assert along is None
        await _type(pilot, "/new")
        await pilot.press("enter")
        await settle(pilot, 8)
        await _type(pilot, "What is a lock file?")
        assert await _send(pilot, models) == ("What is a lock file?", None)


@pytest.mark.parametrize(
    ("pasted", "stands"),
    [
        ("one line\n", "one line"),
        ("\n\none line\r\n", "one line"),
        ("  two words  ", "  two words  "),
        ("\n\n", ""),
        ("", ""),
        ("first\n\nthird\n\n", "[pasted 3 lines]"),
    ],
)
async def test_ac207_only_several_lines_get_a_mark(
    models: _Models, pasted: str, stands: str
) -> None:
    """P5: empty lines around a text are not counted."""
    async with _app(models).run_test(size=(80, 24)) as pilot:
        await settle(pilot, 8)
        assert await _paste(pilot, pasted) == stands


async def test_ac207_a_pasted_text_takes_the_place_of_what_is_marked(
    models: _Models,
) -> None:
    async with _app(models).run_test(size=(80, 24)) as pilot:
        await settle(pilot, 8)
        await _type(pilot, "Explain THIS please")
        _prompt(pilot).selection = type(_prompt(pilot).selection)(8, 12)
        assert await _paste(pilot, CODE) == f"Explain {FIVE} please"


async def test_ac207_one_very_long_line_gets_a_mark_too(models: _Models) -> None:
    """P11: a program takes no argument of 200,000 letters."""
    line = "x = 1; " * 20_000
    async with _app(models).run_test(size=(80, 24)) as pilot:
        await settle(pilot, 8)
        await _type(pilot, "Shorten ")
        said = await _paste(pilot, line)
        assert len(said) < 60
        assert "140,000 characters" in said
        task, along = await _send(pilot, models)
        assert task == said
        assert along is not None
        assert [one.text for one in along.texts] == [line]


async def test_ac207_ten_thousand_lines_go_whole_or_the_task_is_not_sent(
    models: _Models,
) -> None:
    """P6, P7: the task comes back, so that nothing has to be typed again."""
    small = "\n".join(str(number) for number in range(10_000))
    large = "\n".join(f"line {number} of a long log" for number in range(10_000))
    async with _app(models).run_test(size=(100, 30)) as pilot:
        await settle(pilot, 8)
        await _type(pilot, "Add up ")
        assert await _paste(pilot, small) == "Add up [pasted 10,000 lines]"
        _, along = await _send(pilot, models)
        assert along == TaskContext(texts=(Passage(small, "[pasted 10,000 lines]"),))

        sent = len(models.sent)
        await _type(pilot, "Explain ")
        named = await _paste(pilot, large)
        await pilot.press("enter")
        assert await until(pilot, lambda: "too large" in screen_text(pilot.app))
        await settle(pilot, 8)
        assert len(models.sent) == sent
        assert _prompt(pilot).value == named == "Explain [pasted 10,000 lines #2]"


async def test_ac207_a_follow_up_knows_the_text(models: _Models) -> None:
    """P8."""
    async with _app(models).run_test(size=(100, 30)) as pilot:
        await settle(pilot, 8)
        await _type(pilot, "Explain ")
        await _paste(pilot, CODE)
        await _send(pilot, models)
        await _type(pilot, "+ In one sentence, please")
        task, along = await _send(pilot, models)
        assert task == "In one sentence, please"
        assert along is not None
        assert along.texts == ()
        (before,) = along.earlier
        assert isinstance(before, Exchange)
        assert CODE in before.task
        assert f"Explain {FIVE}" in before.task


async def test_ac207_a_task_recalled_with_the_up_key_has_its_text(
    models: _Models,
) -> None:
    """P2: the mark still names the text."""
    async with _app(models).run_test(size=(100, 30)) as pilot:
        await settle(pilot, 8)
        await _type(pilot, "Explain ")
        await _paste(pilot, CODE)
        await _send(pilot, models)
        await pilot.press("up")
        await settle(pilot, 2)
        assert _prompt(pilot).value == f"Explain {FIVE}"
        _, along = await _send(pilot, models)
        assert along is not None
        assert along.texts == (Passage(CODE, FIVE),)


async def test_ac207_a_field_of_a_page_keeps_its_one_line() -> None:
    """P10: a key, copied with the line below it."""
    made, _ = _add_window()
    async with made.run_test(size=(80, 24)) as pilot:
        await _enter(pilot, made, "anthropic")
        field = made.screen.query_one("#ks-field", Input)
        field.focus()
        await pilot.pause()
        made.post_message(events.Paste("sample-key\nand more"))
        await settle(pilot, 4)
        assert field.value == "sample-key"


_KEYS = {" ": "space", "?": "question_mark", "/": "slash", "\r": "enter"}


def _at_once(pilot: Pilot[int], *typed: str | events.Paste) -> None:
    """Queue everything at once, as the terminal delivers what was typed fast."""
    for part in typed:
        if isinstance(part, events.Paste):
            pilot.app.post_message(part)
            continue
        for letter in part:
            pilot.app.post_message(events.Key(_KEYS.get(letter, letter), letter))


async def test_ac207_a_paste_stays_in_its_place_among_fast_letters(
    models: _Models,
) -> None:
    """P12: "What does this do? " and a paste gave "What does this do[pasted 5 lines]? "."""
    async with _app(models).run_test(size=(100, 30)) as pilot:
        await settle(pilot)
        code, other = events.Paste(CODE), events.Paste(OTHER)
        _at_once(pilot, "What does this do? ", code, " Why? ", other)
        assert await until(pilot, lambda: _prompt(pilot).value.count("[pasted") == 2)
        await settle(pilot, 4)
        assert _prompt(pilot).value == f"What does this do? {FIVE} Why? {SECOND}"


async def test_ac207_a_key_pasted_right_after_enter_is_for_the_window_that_opens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P12: it went to the page below, which has no use for it."""
    monkeypatch.setattr(cli_tui, "_HOLD_SECONDS", 60.0)
    made, _ = _add_window()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        table = made.screen.query_one("#providers")
        table.move_cursor(row=[row.value for row in table.rows].index("anthropic"))
        table.focus()
        await settle(pilot, 2)
        _at_once(pilot, "\r", events.Paste("sample-key"))
        assert await until(pilot, lambda: bool(made.screen.query("#ks-field")))
        await settle(pilot, 8)
        assert made.screen.query_one("#ks-field", Input).value == "sample-key"


async def test_ac207_a_key_pasted_while_a_page_opens_is_not_for_the_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P12: /config, Enter, and the key at once: it stood in the prompt."""
    monkeypatch.setattr(cli_tui, "_HOLD_SECONDS", 60.0)
    made, _ = _add_window()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        prompt = _prompt(pilot)
        _at_once(pilot, "/config\r", events.Paste("sample-key"))
        assert await until(pilot, lambda: isinstance(made.screen, ProvidersScreen))
        await settle(pilot, 8)
        assert prompt.value == ""
