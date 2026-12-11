"""The model picker's rows, as the operator saw them on 2026-12-05 (OMN-26620:
a screenshot and "fix it"; fixes 1-4 approved, "make sure hot keys should
work", and ctrl+k chosen to change the key).

Failure modes, each seen in that screenshot or found checking its keys:
  C1  two columns touch: "tools, reason, vision● Ready".
  C2  a status wraps onto three lines: "● Not working: test failed". The
      list says "● Not working"; the details (Enter) keep onex's full words,
      never the provider's own error text.
  C3  four capabilities wrap onto two lines while Context, In and Out sit
      half empty.
  C4  the bottom line repeats the header's "3 yours" when nothing changed;
      after a change it says so, with a blank line above it.
  C5  a key the window names does nothing: "k change key" typed k into the
      search. ctrl+k changes the key from the list and from the search box;
      every key in the window's ? list still does what it says.
"""

from __future__ import annotations

import pytest

from omnimarket.models.model_catalog_entry import ModelCatalogEntry
from omnimarket.nodes.node_onex_setup_effect.cli_model_table import entry_key
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    model_entry,
    offline,
    screen_text,
    settle,
)
from tests.unit.nodes.node_onex_setup_effect.selection_screen_support import (
    lines_of,
    text_of,
)
from tests.unit.nodes.node_onex_setup_effect.test_provider_add_window_omn26620 import (
    _FIRST,
    _NEW,
)
from tests.unit.nodes.node_onex_setup_effect.test_provider_picker_omn26620 import (
    _picker,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_SIZE = (150, 44)  # the operator's window
_LONG = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"
_FAILED = "openrouter/free"
_FLINT = "recursive/flint-v1.1:free"
_NOVA = "amazon/nova-2-lite-v1"


def _entry(
    model: str, status: str, caps: tuple[str, ...], **more: object
) -> ModelCatalogEntry:
    return model_entry(model, status=status).model_copy(
        update={"capabilities": dict.fromkeys(caps, "yes"), **more}
    )


_ENTRIES = (
    _entry(_LONG, "ready", ("Tools", "Reason", "Vision")),
    _entry(
        _FAILED,
        "failed",
        ("Tools", "Reason", "Vision", "JSON"),
        status_reason="private upstream error",
    ),
    _entry(_FLINT, "ready", ("Tools", "Reason")),
    _entry(_NOVA, "listed", ("Tools", "Reason", "Vision", "Files")),
)
_YOURS = {entry_key(e) for e in _ENTRIES[:3]}


async def _shown(pilot, table) -> None:
    """The four rows of the screenshot, three of them saved."""
    table.saved = set(_YOURS)
    table.set_entries(_ENTRIES)
    await settle(pilot)


def _row(made, rows, model: str) -> tuple[int, list[str]]:
    """The row's height and its lines' text."""
    key = next(k for k in rows.rows if str(k.value).endswith("\t" + model))
    height = rows.rows[key].height
    lines = [text_of(line) for line in lines_of(made, rows)]
    first = next(i for i, line in enumerate(lines) if model[:20] in line)
    return height, lines[first : first + height]


async def test_columns_never_touch() -> None:
    """C1: every column ends with a free cell before the next begins."""
    async with _picker(_SIZE) as (pilot, made, table, _):
        await _shown(pilot, table)
        rows = table.query_one("#mt-rows")
        starts, at = [], 0
        for column in rows.columns.values():
            starts.append(at)
            at += column.get_render_width(rows)
        for model in (_LONG, _FAILED, _FLINT, _NOVA):
            _, lines = _row(made, rows, model)
            for line in lines:
                for start in starts[2:]:  # after the tick box and the name
                    if start < len(line) and line[start].strip():
                        assert not line[start - 1].strip(), (model, line, start)


async def test_status_and_capabilities_on_one_line() -> None:
    """C2, C3: one line for every row whose name fits; the reason in details."""
    async with _picker(_SIZE) as (pilot, made, table, _):
        await _shown(pilot, table)
        rows = table.query_one("#mt-rows")
        for model in (_FAILED, _FLINT, _NOVA):
            height, lines = _row(made, rows, model)
            assert height == 1, (model, lines)
        _, (failed,) = _row(made, rows, _FAILED)
        assert "tools, reason, vision, json" in failed, failed
        assert failed.rstrip().endswith("● Not working"), failed
        _, (nova,) = _row(made, rows, _NOVA)
        assert "tools, reason, vision, files" in nova, nova
        rows.move_cursor(
            row=rows.get_row_index(
                next(k for k in rows.rows if str(k.value).endswith("\t" + _FAILED))
            )
        )
        rows.focus()
        await pilot.press("enter")
        await settle(pilot)
        assert type(made.screen).__name__ == "ModelDetailsScreen"
        said = " ".join(str(w.render()) for w in made.screen.query("Static"))
        assert "● Not working: test failed" in said, said
        assert "private upstream error" not in said, said  # a provider's own text


async def test_bottom_line_only_after_a_change() -> None:
    """C4: the window opens on a saved model, ticked; nothing has changed."""
    async with _picker(_SIZE) as (pilot, made, table, _):
        assert [e.model_id for e in table.ticked] == [_FIRST]
        basket = made.screen.query_one("#basket")
        said = str(basket.render()).strip()
        assert "yours" not in said, said
        assert "1 yours" in " ".join(screen_text(made).split())  # the header's
        rows = table.query_one("#mt-rows")
        rows.focus()
        rows.move_cursor(
            row=rows.get_row_index(
                next(k for k in rows.rows if str(k.value).endswith("\t" + _NEW))
            )
        )
        await pilot.press("space")
        await settle(pilot)
        said = str(basket.render())
        assert "1 newly ticked: " + _NEW in said, said
        lines = screen_text(made).splitlines()
        at = next(i for i, line in enumerate(lines) if "newly ticked" in line)
        assert not lines[at - 1].strip("│ "), lines[at - 2 : at + 1]


async def test_every_named_key_works() -> None:
    """C5: the keys the window names, from the list and from the search.
    ctrl+s is pressed in test_untick_yours_removes_on_save."""
    async with _picker(_SIZE) as (pilot, made, table, _):
        shown = " ".join(screen_text(made).split())
        assert "ctrl+k change key" in shown, shown
        assert "· k change key" not in shown, shown
        await _shown(pilot, table)
        search = table.query_one("#mt-search")
        rows = table.query_one("#mt-rows")
        rows.focus()
        await pilot.press("slash")
        assert made.screen.focused is search
        await pilot.press("n", "o", "v", "a")
        await settle(pilot)
        assert "1 of 4" in screen_text(made)
        await pilot.press("escape")
        assert search.value == ""
        rows.focus()
        rows.move_cursor(
            row=rows.get_row_index(
                next(k for k in rows.rows if str(k.value).endswith("\t" + _NOVA))
            )
        )
        await pilot.press("space")
        await settle(pilot)
        assert _NOVA in [e.model_id for e in table.ticked]
        await pilot.press("enter")
        await settle(pilot)
        assert type(made.screen).__name__ == "ModelDetailsScreen"
        await pilot.press("escape")
        await settle(pilot)
        await pilot.press("question_mark")
        await settle(pilot)
        keys = " ".join(screen_text(made).split())
        assert "ctrl+k change the key" in keys, keys
        await pilot.press("escape")
        await settle(pilot)
        rows.focus()
        await pilot.press("ctrl+k")  # from the list
        await settle(pilot)
        assert made.screen.query("#ks-field"), screen_text(made)
        await pilot.press("escape")
        await settle(pilot)
        rows.focus()
        await pilot.press("k")  # a letter searches: kimi is found by typing k
        assert search.value == "k"
        await pilot.press("ctrl+k")  # from the search box
        await settle(pilot)
        assert made.screen.query("#ks-field"), screen_text(made)
