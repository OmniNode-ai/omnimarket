# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models shows delegation's real order (OMN-26620 AC73, AC74, AC75).

The operator 2026-12-04: Models and Config are not clear; "hot keys use should
be standard and terminology also standard"; of the full pictures, "do it in
best way with proper space".

Failure modes:
  O1  the list is not in the order delegation uses, or has no numbers.
  O2  a model whose last test failed is numbered, or is not under
      "SKIPPED: NOT WORKING".
  O3  the page claims an order that is not read, or a pick that is not made.
  O4  Enter makes a model first that is not tested or not working.
  O5  a key changes, adds or switches to Auto from Models.
  O6  (a provider's only model: now R3 in test_models_review_omn26620.py)
  O7  t does not test the model's provider, or does not say it tests all of it.
  O8  the Details still draw the fallback diagram, or a raw provider error.
  O9  with no models the page is blank or shows empty boxes.
  O10 text is cut off, columns do not line up, or a panel has no space inside.
"""

from __future__ import annotations

import pytest
from textual.widgets import Button, DataTable

from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiSelection
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_usage import (
    ModelTuiUsage,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    AION2,
    AION3,
    GEMINI,
    LOCAL_URL,
    QWEN,
    Backend,
    app,
    command,
    model_entry,
    offline,
    panels,
    screen_lines,
    screen_text,
    settle,
    start,
    text_in,
    usage,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_SIZE = (120, 34)
# Amended 2026-12-06 (OMN-26620 Amendment 23, item 27): the line says what is
# tried after 1, as delegation does it (selected_model_routes, then Claude Code).
_LINE = "1 is your pick. If it fails, 2 is tried, then 3, then Claude Code."


def _reordered():
    """Delegation tries Gemini before aion-3.0: not the stored order."""
    return usage().model_copy(update={"order": (QWEN, GEMINI, AION3)})


async def _open(pilot) -> None:
    await start(pilot)
    await command(pilot, "model")
    await settle(pilot, 12)


def _row(text: str, name: str) -> str:
    """The list's line for ``name`` (the first one: Details come after)."""
    for line in text.splitlines():
        if name in line:
            return line
    raise AssertionError(f"no line holds {name!r}:\n{text}")


def _order_panel(the_app) -> str:
    return text_in(the_app, the_app.screen.query_one("#models-panel"))


def _details(the_app) -> str:
    return " ".join(str(the_app.screen.query_one("#model-text").render()).split())


def _note(the_app) -> str:
    return " ".join(str(the_app.screen.query_one("#pnote").render()).split())


async def _go_to(pilot, the_app, model: str) -> None:
    table = the_app.screen.query_one("#models")
    grid = table.query_one(DataTable)
    row = next(
        i
        for i, key in enumerate(grid.rows)
        if str(key.value).split("\t")[1:2] == [model]
    )
    grid.focus()
    grid.move_cursor(row=row)
    await settle(pilot)


def _calls(backend: Backend, *head: str) -> list[tuple[str, ...]]:
    return [c for c in backend.calls if c[: len(head)] == head]


async def test_models_show_delegation_order() -> None:
    """O1: columns, numbers in delegation's order, and the one line."""
    the_app = app(reading=_reordered)
    async with the_app.run_test(size=_SIZE) as pilot:
        await _open(pilot)
        shown = _order_panel(the_app)
        head = _row(shown, "Provider")
        at = [head.index(w) for w in ("#", "Model", "Provider", "Price / 1M", "Status")]
        assert at == sorted(at), head
        # AC25 amended 2026-12-05: the selected row's bar sits in its first cell.
        lines = shown.replace("\u258c", " ").splitlines()
        numbered = [
            (line.split()[1], line.split()[2])
            for line in lines
            if line.split()[1:2] and line.split()[1] in ("1", "2", "3")
            if "●" in line
        ]
        assert numbered == [
            ("1", QWEN),
            # Amended 2026-12-06 (OMN-26620 Amendment 22, AC110): full ids, never cut.
            ("2", "google/gemini-3-flash"),
            ("3", "aion-labs/aion-3.0"),
        ], shown
        assert _LINE in shown, shown
        assert "$3.00 / $6.00" in _row(shown, "aion-3.0"), shown
        assert "Not tested" in _row(shown, "aion-3.0"), shown
        assert "Ready" in _row(shown, "gemini-3-flash"), shown
        assert "Models  the order tasks try" in screen_text(the_app)
        assert "Order" in panels(the_app)


async def test_failed_models_under_skipped() -> None:
    """O2: the heading, a blank row each side of it, no number under it."""
    the_app = app()
    async with the_app.run_test(size=_SIZE) as pilot:
        await _open(pilot)
        lines = _order_panel(the_app).splitlines()
        head = next(i for i, s in enumerate(lines) if "SKIPPED: NOT WORKING" in s)
        assert not lines[head - 1].strip(" │"), lines
        assert not lines[head + 1].strip(" │"), lines
        row = lines[head + 2]
        assert "aion-2.0" in row, lines
        assert "Not working" in row, lines
        # Amended 2026-12-06 (OMN-26620 Amendment 22, AC110): full ids, never cut.
        assert row.strip(" │").startswith("aion-labs/aion-2.0"), row
        assert not any("aion-2.0" in s for s in lines[:head]), lines


async def test_no_skipped_group_when_all_work() -> None:
    """O2: no heading with nothing under it, and the line fits two models."""

    def chosen() -> ModelTuiSelection:
        return ModelTuiSelection(
            entries=(
                model_entry(QWEN, provider="local", url=LOCAL_URL),
                model_entry(GEMINI),
            ),
            first=("local", QWEN),
            first_url=LOCAL_URL,
        )

    the_app = app(chosen=chosen)
    async with the_app.run_test(size=_SIZE) as pilot:
        await _open(pilot)
        shown = _order_panel(the_app)
        assert "SKIPPED" not in shown, shown
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 27).
        assert "1 is your pick. If it fails, 2 is tried, then Claude Code." in shown, (
            shown
        )


async def test_no_pick_and_no_order_are_said_honestly() -> None:
    """O3: Auto claims no pick; an unread order numbers only the pick."""

    def auto() -> ModelTuiSelection:
        return ModelTuiSelection(
            entries=(model_entry(AION3, status="untested"), model_entry(GEMINI)),
        )

    the_app = app(chosen=auto)
    async with the_app.run_test(size=_SIZE) as pilot:
        await _open(pilot)
        shown = _order_panel(the_app)
        assert "No pick yet: this is delegation's own order." in shown, shown
        assert "your pick." not in shown

    the_app = app(reading=lambda: usage().model_copy(update={"order": ()}))
    async with the_app.run_test(size=_SIZE) as pilot:
        await _open(pilot)
        shown = _order_panel(the_app)
        assert "delegation's own order." not in shown, shown
        # Amended 2026-12-06 (OMN-26620 Amendment 22, AC110): full ids, never cut.
        assert _row(shown, "gemini-3-flash").split()[1] == "google/gemini-3-flash", (
            shown
        )
        assert "If 1 fails" not in _details(the_app)


async def test_only_ready_can_be_first() -> None:
    """O4: Ready is made first; untested and failing are not."""
    backend = Backend()
    the_app = app(backend)
    async with the_app.run_test(size=_SIZE) as pilot:
        await _open(pilot)
        await _go_to(pilot, the_app, AION3)
        await pilot.press("enter")
        await settle(pilot, 12)
        # Amended 2026-12-06 (OMN-26620 Amendment 22, AC110): full ids, never cut.
        assert (
            "Test aion-labs/aion-3.0 first: press t. Only a Ready model can be 1st."
            in _note(the_app)
        )
        await _go_to(pilot, the_app, AION2)
        await pilot.press("enter")
        await settle(pilot, 12)
        assert "cannot be 1st" in _note(the_app)
        assert _calls(backend, "models", "first") == []
        await _go_to(pilot, the_app, GEMINI)
        await pilot.press("enter")
        await settle(pilot, 12)
    assert _calls(backend, "models", "first") == [
        ("models", "first", "openrouter", GEMINI)
    ]


async def test_models_has_no_key_actions() -> None:
    """O5, O8: no key, add or Auto keys; the one hint line; one sentence."""
    backend = Backend()
    the_app = app(backend)
    async with the_app.run_test(size=_SIZE) as pilot:
        await _open(pilot)
        actions = {b.action for b in type(the_app.screen).BINDINGS}
        assert not actions & {"change_key", "auto", "add"}, actions
        keys = {k for b in type(the_app.screen).BINDINGS for k in b.key.split(",")}
        assert not keys & {"k", "o", "r", "a"}, keys
        await _go_to(pilot, the_app, GEMINI)
        before = len(backend.calls)
        for key in ("k", "o", "a", "r", "plus"):
            await pilot.press(key)
            await settle(pilot, 4)
            assert type(the_app.screen).__name__ == "ModelPickScreen", key
        assert [c for c in backend.calls[before:] if c[0] == "models"] == []
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 35): d details, a
        # key Models binds, is in its footer.
        assert screen_lines(the_app)[-1].strip() == (
            "enter make 1st · t test · x remove · d details · esc back · ? keys"
        )
        said = _details(the_app)
        assert (
            "If 1 fails, 2 is tried, then 3. If none can, Claude Code does it." in said
        ), said
        shown = screen_text(the_app)
        for gone in ("Fallback order", "Your task", "if it fails", "7 days"):
            assert gone not in shown, (gone, shown)


async def test_details_say_the_facts_without_a_raw_error() -> None:
    """O8: the pick is said, and a provider's raw words are not shown."""

    def chosen() -> ModelTuiSelection:
        failed = model_entry(AION2, status="failed").model_copy(
            update={"status_reason": "HTTP 502 upstream_error {request_id: x1}"}
        )
        return ModelTuiSelection(
            entries=(model_entry(QWEN, provider="local", url=LOCAL_URL), failed),
            first=("local", QWEN),
            first_url=LOCAL_URL,
        )

    the_app = app(chosen=chosen)
    async with the_app.run_test(size=_SIZE) as pilot:
        await _open(pilot)
        said = _details(the_app)
        assert "● Ready · your pick" in said, said
        assert "Address 127.0.0.1:8000" in said, said
        assert "Last test today 09:12" not in said, said  # no local record
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 28): "Not measured" is
        # for money; a test with no record is "not recorded".
        assert "Last test not recorded" in said, said
        assert "Context 131k tokens" in said, said
        assert "Price $0, this computer" in said, said
        await _go_to(pilot, the_app, AION2)
        assert "Not working: " in _details(the_app)
        assert "upstream_error" not in screen_text(the_app)


async def test_test_key_tests_the_provider_and_says_so() -> None:
    """O7."""
    backend = Backend(delay=0.05)
    the_app = app(backend)
    async with the_app.run_test(size=_SIZE) as pilot:
        await _open(pilot)
        await _go_to(pilot, the_app, AION3)
        await pilot.press("t")
        await pilot.pause()
        assert "every model of OpenRouter" in _note(the_app), _note(the_app)
        await pilot.pause(1.0)
        await settle(pilot, 12)
        assert "Tested every model of OpenRouter." in _note(the_app), _note(the_app)
    assert _calls(backend, "models", "test") == [
        ("models", "test", "openrouter", "--each-model", "--json")
    ]


async def test_a_test_that_cannot_run_is_not_called_tested() -> None:
    """O7: the CLI failed before testing anything."""
    the_app = app(Backend(fail=(("models", "test"),)))
    async with the_app.run_test(size=_SIZE) as pilot:
        await _open(pilot)
        await _go_to(pilot, the_app, AION3)
        await pilot.press("t")
        await settle(pilot, 16)
        said = _note(the_app)
        assert "OpenRouter could not be tested. Press t to try again." in said, said
        assert "Tested every" not in said, said


@pytest.mark.parametrize("key", ["x", "delete"])
async def test_remove_model_asks_once(key: str) -> None:
    """O6: one question, Cancel / Remove; only Remove removes."""
    backend = Backend()
    the_app = app(backend)
    async with the_app.run_test(size=_SIZE) as pilot:
        await _open(pilot)
        await _go_to(pilot, the_app, GEMINI)
        for leave in ("escape", "enter"):  # Cancel holds the keyboard
            await pilot.press(key)
            await settle(pilot, 8)
            labels = [str(b.label) for b in the_app.screen.query(Button)]
            assert labels == ["Cancel", "Remove"], labels
            await pilot.press(leave)
            await settle(pilot, 8)
            assert type(the_app.screen).__name__ == "ModelPickScreen"
        assert _calls(backend, "models", "remove") == []
        await pilot.press(key)
        await settle(pilot, 8)
        await pilot.click("#rm-yes")
        await settle(pilot, 16)
        assert type(the_app.screen).__name__ == "ModelPickScreen"
    assert _calls(backend, "models", "remove") == [
        ("models", "remove", "openrouter", "--model", GEMINI)
    ]


async def test_a_refused_removal_is_plain() -> None:
    """O6: the CLI's words, with their terminal command, stay off the screen."""

    class Refusing(Backend):
        async def capture(
            self, argv: tuple[str, ...], stdin: str | None = None
        ) -> tuple[int, str, str]:
            if argv[:2] == ("models", "remove"):
                self.calls.append(argv)
                return 1, "", "Error: delete the key with: onex models remove x"
            return await super().capture(argv, stdin)

    the_app = app(Refusing())
    async with the_app.run_test(size=_SIZE) as pilot:
        await _open(pilot)
        await _go_to(pilot, the_app, GEMINI)
        await pilot.press("x")
        await settle(pilot, 8)
        await pilot.click("#rm-yes")
        await settle(pilot, 16)
        assert "onex models" not in screen_text(the_app)
        # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the menu and every hint name /config and /model, not /providers or /models.
        assert "on Providers (/config)" in _note(the_app), _note(the_app)


@pytest.mark.parametrize("size", [(120, 34), (80, 24)])
async def test_no_models_says_where_they_come_from(size: tuple[int, int]) -> None:
    """O9."""
    the_app = app(chosen=lambda: ModelTuiSelection(entries=()))
    async with the_app.run_test(size=size) as pilot:
        await _open(pilot)
        flat = " ".join(screen_text(the_app).replace("│", " ").split())
        assert (
            # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the menu and every hint name /config and /model, not /providers or /models.
            "No models yet. Add a provider on Providers (/config), and its models "
            "show here." in flat
        ), flat
        assert "Details" not in flat, flat
        assert "Price / 1M" not in flat, flat


@pytest.mark.parametrize("size", [(120, 34), (80, 24)])
async def test_models_fit_and_line_up(size: tuple[int, int]) -> None:
    """O10: nothing cut, status in one column, space inside the panel."""
    long = "meta-llama/llama-4-maverick-17b-128e-instruct-with-a-long-tail"

    def chosen() -> ModelTuiSelection:
        return ModelTuiSelection(
            entries=(
                model_entry(QWEN, provider="local", url=LOCAL_URL),
                model_entry(long, price_in="0.20", price_out="0.60"),
                model_entry(AION2, status="failed"),
            ),
            first=("local", QWEN),
            first_url=LOCAL_URL,
        )

    def reading() -> ModelTuiUsage:
        return usage().model_copy(update={"order": (QWEN, long)})

    the_app = app(chosen=chosen, reading=reading)
    async with the_app.run_test(size=size) as pilot:
        await _open(pilot)
        assert "…" not in screen_text(the_app), screen_text(the_app)
        # AC25 amended 2026-12-05: the selected row's bar sits in its first cell.
        lines = _order_panel(the_app).replace("\u258c", " ").splitlines()
        # One blank row inside the top border, two columns in from the side.
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 36): not below 30
        # rows on a narrow window, where Order keeps no blank rows.
        if size[1] >= 30:
            assert not lines[1].strip(" │"), lines
        assert all(s[1:3] == "  " for s in lines[1:-1]), lines
        # Amended 2026-12-06 (Amendment 23, item 36): the one-line summary of
        # the selected model (with "pgdn details") is not a row of the table.
        dots = {s.index("●") for s in lines if "●" in s and "pgdn details" not in s}
        head = next(s for s in lines if "Status" in s)
        assert dots == {head.index("Status")}, lines
        flat = "".join(
            s.replace("│", "").split()[1]
            for s in lines
            if "llama" in s or "tail" in s
            if len(s.replace("│", "").split()) > 1
        )
        assert flat, lines
        assert screen_lines(the_app)[-2].strip() == "", screen_text(the_app)
        # Down past the last model shows the Details, by keyboard alone.
        for _ in range(4):
            await pilot.press("down")
        await settle(pilot, 8)
        shown = screen_text(the_app)
        assert "If none can, Claude Code does it." in shown, shown
        assert "…" not in shown, shown


async def test_remove_window_is_spaced() -> None:
    """O10: a blank row under the title, one above the right-aligned buttons."""
    the_app = app()
    async with the_app.run_test(size=_SIZE) as pilot:
        await _open(pilot)
        await _go_to(pilot, the_app, GEMINI)
        await pilot.press("x")
        await settle(pilot, 8)
        box = the_app.screen.query_one("#rm-box")
        lines = text_in(the_app, box).splitlines()
        assert not lines[1].strip(" │"), lines
        buttons = next(i for i, s in enumerate(lines) if "Cancel" in s)
        assert not lines[buttons - 1].strip(" │"), lines
        assert lines[buttons].rstrip(" │").endswith("Remove"), lines


async def test_ctrl_c_asks_while_a_model_test_runs() -> None:
    """AC39 on the Models page: Ctrl+C during t asks "Stop it and quit?";
    Esc keeps onex open, Stop and quit quits."""
    backend = Backend(delay=60)
    the_app = app(backend)
    async with the_app.run_test(size=_SIZE) as pilot:
        await _open(pilot)
        await _go_to(pilot, the_app, AION3)
        await pilot.press("t")
        await settle(pilot)
        await pilot.press("ctrl+c")
        await settle(pilot)
        assert "Stop it and quit?" in screen_text(the_app)
        await pilot.press("escape")
        await settle(pilot)
        assert the_app.is_running
        assert "Stop it and quit?" not in screen_text(the_app)
        await pilot.press("ctrl+c")
        await settle(pilot)
        await pilot.press("tab", "enter")
        await settle(pilot)
        assert the_app.return_code == 0
