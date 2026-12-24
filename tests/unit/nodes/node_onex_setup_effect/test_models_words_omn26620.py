# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Everything Models opens or says uses the page's words (OMN-26620 AC63-AC66).

The operator 2026-12-04: "hot keys use should be standard and terminology also
standard"; of the full pictures, "do it in best way with proper space".

Failure modes:
  W1  testing from Models shows a provider's raw error, or old words.
  W2  a refused "make 1st" shows the CLI's raw words, or a red pop-up.
  W3  the d window says FAILED or UNTESTED, or the provider's raw reason, or
      has no space under its title.
  W4  a long model name is cut with "…" in the Details.
  W5  with more models than fit, the cursor leaves what is on screen.
  W6  the ? list still names the page or its keys the old way.
  W7  at 80x24 what the page just said is below the fold.
"""

from __future__ import annotations

import json

import pytest
from textual.widgets import DataTable

from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiSelection
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)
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
    replies,
    screen_text,
    settle,
    start,
    text_in,
    usage,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_SIZES = [(120, 34), (80, 24)]
_RAW = "HTTP 502 upstream_error request_id=x1"
_LONG = "meta-llama/llama-4-maverick-17b-128e-instruct-with-a-very-long-tail-name"


async def _open(pilot) -> None:
    await start(pilot)
    await command(pilot, "model")
    await settle(pilot, 12)


async def _go_to(pilot, the_app, model: str) -> None:
    grid = the_app.screen.query_one("#models").query_one(DataTable)
    row = next(
        i
        for i, key in enumerate(grid.rows)
        if str(key.value).split("\t")[1:2] == [model]
    )
    grid.focus()
    grid.move_cursor(row=row)
    await settle(pilot)


def _popups(the_app, severity: str) -> list[str]:
    """The words of each pop-up raised, by its severity."""
    return [n.message for n in the_app._notifications if n.severity == severity]


def _note(the_app) -> str:
    return " ".join(str(the_app.screen.query_one("#pnote").render()).split())


def _tested(status: str) -> Backend:
    found = replies()
    found[("models", "test")] = json.dumps(
        {"model": AION3, "status": status, "reason": _RAW}
    )
    return Backend(by_command=found)


@pytest.mark.parametrize("status", ["failed", "throttled"])
async def test_a_failed_test_is_said_plainly(status: str) -> None:
    """W1."""
    the_app = app(_tested(status))
    async with the_app.run_test(size=(120, 34)) as pilot:
        await _open(pilot)
        await _go_to(pilot, the_app, AION3)
        await pilot.press("t")
        await settle(pilot, 20)
        raised = [n.message for n in the_app._notifications]
        shown = screen_text(the_app) + " ".join(raised)
        assert "upstream_error" not in shown, shown
        assert "was added" not in shown, shown
        assert _popups(the_app, "error") == []
        assert (
            "Tested every model of OpenRouter. 1 did not pass: press t to try again."
            in _note(the_app)
        ), _note(the_app)


async def test_a_passed_test_pops_up_done() -> None:
    """W1."""
    the_app = app(_tested("passed"))
    # A busy machine may take longer than the pop-up's own 3 s to get to the look.
    the_app._toasts._seconds = dict.fromkeys(the_app._toasts._seconds, 60.0)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await _open(pilot)
        await _go_to(pilot, the_app, AION3)
        await pilot.press("t")
        await settle(pilot, 20)
        said = _popups(the_app, "information")
        assert said == ["✓ Tested every model of OpenRouter."], said


async def test_a_refused_make_first_is_plain() -> None:
    """W2."""
    the_app = app(Backend(fail=(("models", "first"),)))
    async with the_app.run_test(size=(120, 34)) as pilot:
        await _open(pilot)
        await _go_to(pilot, the_app, GEMINI)
        await pilot.press("enter")
        await settle(pilot, 20)
        assert "the provider refused it" not in screen_text(the_app)
        assert _popups(the_app, "error") == []
        assert "gemini-3-flash was not made 1st. Run /doctor to find why." in _note(
            the_app
        ), _note(the_app)


def _failing() -> ModelTuiSelection:
    failed = model_entry(AION2, status="failed").model_copy(
        update={"status_reason": _RAW}
    )
    return ModelTuiSelection(entries=(failed,))


@pytest.mark.parametrize("size", _SIZES)
async def test_the_details_window_uses_the_page_words(size: tuple[int, int]) -> None:
    """W3."""
    the_app = app(chosen=_failing)
    async with the_app.run_test(size=size) as pilot:
        await _open(pilot)
        await pilot.press("d")
        await settle(pilot, 8)
        window = the_app.screen.query_one("#md")
        lines = text_in(the_app, window).splitlines()
        title = next(i for i, s in enumerate(lines) if "Model details" in s)
        assert not lines[title + 1].strip(" │"), lines
        said = " ".join(
            " ".join(str(w.render()) for w in window.query("Static")).split()
        )
        assert "Not working" in said, said
        assert "last test failed" in said, said
        assert "FAILED" not in said, said
        assert "upstream_error" not in said, said


@pytest.mark.parametrize("size", _SIZES)
async def test_a_long_name_is_never_cut(size: tuple[int, int]) -> None:
    """W4."""

    def chosen() -> ModelTuiSelection:
        return ModelTuiSelection(
            entries=(model_entry(_LONG),), first=("openrouter", _LONG)
        )

    def reading() -> ModelTuiUsage:
        return usage().model_copy(update={"order": (_LONG,)})

    the_app = app(chosen=chosen, reading=reading)
    async with the_app.run_test(size=size) as pilot:
        await _open(pilot)
        assert "…" not in screen_text(the_app), screen_text(the_app)
        short = _LONG.rsplit("/", 1)[-1]
        # In the border where it fits, else folded in the body: whole either way.
        title = str(the_app.screen.query_one("#model-details").border_title)
        said = str(the_app.screen.query_one("#model-text").render())
        assert short in title + "".join(said.split()), (title, said)


def _many() -> ModelTuiSelection:
    names = [f"vendor/model-{n:02d}" for n in range(24)]
    return ModelTuiSelection(
        entries=(
            model_entry(QWEN, provider="local", url=LOCAL_URL),
            *(model_entry(name) for name in names),
            model_entry(AION2, status="failed"),
        ),
        first=("local", QWEN),
        first_url=LOCAL_URL,
    )


@pytest.mark.parametrize("size", _SIZES)
async def test_the_cursor_stays_on_screen_in_a_long_list(
    size: tuple[int, int],
) -> None:
    """W5: every row on the way down and back up is drawn."""

    def reading() -> ModelTuiUsage:
        return usage().model_copy(
            update={"order": (QWEN, *(f"vendor/model-{n:02d}" for n in range(24)))}
        )

    the_app = app(chosen=_many, reading=reading)
    names = [QWEN, *(f"model-{n:02d}" for n in range(24)), "aion-2.0"]
    async with the_app.run_test(size=size) as pilot:
        await _open(pilot)
        for key, walk in (("down", names[1:]), ("up", names[-2::-1])):
            for name in walk:
                await pilot.press(key)
                await settle(pilot, 3)
                # The row itself (its price), not the Details' title.
                rows = [
                    s
                    for s in screen_text(the_app).splitlines()
                    if name in s and "$" in s
                ]
                assert rows, (key, name, screen_text(the_app))


async def test_the_keys_list_names_the_page_as_it_is() -> None:
    """W6."""
    group = next(g for g in tui_design().keys if g.title.startswith("Model"))
    assert group.title == "Models"
    assert group.rows == (
        ("enter", "make this model 1st"),
        ("t", "test the model's provider"),
        ("x", "remove the model"),
        ("u", "undo a removal, for 8 s"),
        ("d", "model details"),
        # Amended 2026-12-05 (key audit 1): one key per row.
        ("pgdn", "details below"),
        ("pgup", "list above"),
    )


@pytest.mark.parametrize("size", _SIZES)
@pytest.mark.parametrize("many", [False, True])
async def test_what_the_page_says_is_on_screen(
    size: tuple[int, int], many: bool
) -> None:
    """W7: the sentence that refuses Enter is drawn whole."""
    the_app = app(chosen=_many) if many else app()
    async with the_app.run_test(size=size) as pilot:
        await _open(pilot)
        await _go_to(pilot, the_app, AION2)
        await pilot.press("enter")
        await settle(pilot, 12)
        flat = " ".join(screen_text(the_app).replace("│", " ").split())
        assert "Press t to test it again." in flat, screen_text(the_app)
        assert "is not working, so it cannot be 1st." in flat, screen_text(the_app)
        # The row it is about is still on screen too.
        assert any(
            "aion-2.0" in s and "$" in s for s in screen_text(the_app).splitlines()
        ), screen_text(the_app)
