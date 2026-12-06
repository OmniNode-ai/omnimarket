# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The eight faults an independent review found on Models (OMN-26620 AC64-AC75).

One test per fault, named for it:
  R1  two servers with the same model id: the wrong one is numbered.
  R2  a failed model is numbered, even first, instead of listed as skipped.
  R3  x on a provider's only model asks nothing and removes nothing.
  R4  a refused key reads "Not working" in the Details.
  R5  the d window says the old status words and the stored diagnostic.
  R6  testing a saved model says it was added, and not "Key refused".
  R7  a long name is clipped in the Details at 120x34.
  R8  at 80x24 the Details of a middle row cannot be reached.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from textual.widgets import Button, DataTable

from omnimarket.handlers import delegation_first_choice
from omnimarket.nodes.node_onex_setup_effect import cli_usage
from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiSelection
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    AION2,
    AION3,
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
    usage,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_ONE = "http://127.0.0.1:8001"
_TWO = "http://127.0.0.1:8002"
_LONG = "research-instruct-long-context-quantized-preview-2026"


async def _open(pilot) -> None:
    await start(pilot)
    await command(pilot, "model")
    await settle(pilot, 12)


def _grid(the_app) -> DataTable:
    return the_app.screen.query_one("#models").query_one(DataTable)


async def _go_to(pilot, the_app, model: str) -> None:
    grid = _grid(the_app)
    row = next(
        i
        for i, key in enumerate(grid.rows)
        if str(key.value).split("\t")[1:2] == [model]
    )
    grid.focus()
    grid.move_cursor(row=row)
    await settle(pilot)


def _flat(the_app) -> str:
    return " ".join(screen_text(the_app).replace("│", " ").split())


def _lines(the_app, *needles: str) -> list[str]:
    return [
        s for s in screen_text(the_app).splitlines() if all(n in s for n in needles)
    ]


def _routes(*routes: tuple[str, str, str], order: tuple[str, ...]):
    return lambda: usage().model_copy(update={"order": order, "routes": routes})


def test_the_reading_keeps_each_routes_identity(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """R1: the endpoint and backend delegation names are read, not only the id."""
    route = SimpleNamespace(
        backend_id="local-url-2",
        model_id="demo",
        endpoint_ref=f"{_TWO}/v1/chat/completions",
    )
    monkeypatch.setattr(
        delegation_first_choice,
        "selected_model_routes",
        lambda *_args, **_kwargs: (route,),
    )
    found = cli_usage.read_usage(tmp_path / "none.db")
    assert found.order == ("demo",)
    assert found.routes == (("", "demo", f"{_TWO}/v1/chat/completions"),)


async def test_the_server_delegation_names_is_numbered() -> None:
    """R1."""

    def chosen() -> ModelTuiSelection:
        return ModelTuiSelection(
            entries=(
                model_entry("demo", provider="local", url=_ONE),
                model_entry("demo", provider="local", url=_TWO),
            )
        )

    reading = _routes(("", "demo", f"{_TWO}/v1/chat/completions"), order=("demo",))
    the_app = app(chosen=chosen, reading=reading)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await _open(pilot)
        first = next(str(k.value) for k in _grid(the_app).rows)
        assert _TWO in first, [str(k.value) for k in _grid(the_app).rows]


@pytest.mark.parametrize("picked", [False, True])
@pytest.mark.parametrize("size", [(120, 34), (80, 24)])
async def test_a_failed_model_is_skipped_and_never_first(
    picked: bool, size: tuple[int, int]
) -> None:
    """R2: AC73 puts it under Skipped with no number, even while delegation's
    order still names its endpoint; the next model is 1."""

    def chosen() -> ModelTuiSelection:
        return ModelTuiSelection(
            entries=(
                model_entry("demo", provider="local", url=LOCAL_URL, status="failed"),
                model_entry(AION3),
            ),
            first=("local", "demo") if picked else None,
            first_url=LOCAL_URL if picked else None,
        )

    reading = _routes(
        ("", "demo", f"{LOCAL_URL}/v1/chat/completions"),
        ("openrouter", AION3, "https://example.invalid/v1/chat/completions"),
        order=("demo", AION3),
    )
    the_app = app(chosen=chosen, reading=reading)
    async with the_app.run_test(size=size) as pilot:
        await _open(pilot)
        # AC25 amended 2026-12-05: the selected row's bar sits in its first cell.
        screen = screen_text(the_app).replace("\u258c", " ")
        lines = screen.splitlines()
        heading = next(i for i, s in enumerate(lines) if "SKIPPED" in s)
        failed = next(
            i
            for i, s in enumerate(lines)
            if "demo" in s and "Not working" in s and "$" in s
        )
        assert failed > heading, screen
        assert " 1 " not in lines[failed], screen
        first = _lines(the_app, "aion-3.0", "$")[0].replace("\u258c", " ")
        assert " 1 " in first, screen


def _one_hosted(local: str = "ready"):
    def chosen() -> ModelTuiSelection:
        return ModelTuiSelection(
            entries=(
                model_entry(QWEN, provider="local", url=LOCAL_URL, status=local),
                model_entry(AION3),
            )
        )

    return chosen


@pytest.mark.parametrize("key", ["x", "delete"])
@pytest.mark.parametrize(
    ("local", "extra"), [("ready", ()), ("failed", ("--allow-last",))]
)
async def test_a_providers_only_model_is_asked_about_and_removed(
    key: str, local: str, extra: tuple[str, ...]
) -> None:
    """R3: one question, which says the provider and its key go too."""
    backend = Backend()
    the_app = app(backend, chosen=_one_hosted(local))
    async with the_app.run_test(size=(80, 24)) as pilot:
        await _open(pilot)
        await _go_to(pilot, the_app, AION3)
        await pilot.press(key)
        await settle(pilot, 8)
        said = _flat(the_app)
        if extra:
            # The only runnable model, delegation on: amendment 18 AC87 gives
            # the question its words, and Keep it holds the keyboard.
            assert "can't run tasks" in said, said
            assert "delegation turns off" in said, said
            assert str(the_app.screen.focused.label) == "Keep it"
        else:
            assert "also removes OpenRouter and its key" in said, said
            assert "can't run tasks" not in said, said
            assert str(the_app.screen.focused.label) == "Cancel"
        assert not [c for c in backend.calls if c[:2] == ("models", "remove")]
        the_app.screen.query_one("#rm-yes", Button).press()
        await settle(pilot, 20)
        assert [c for c in backend.calls if c[:2] == ("models", "remove")] == [
            ("models", "remove", "openrouter", *extra)
        ]


def _refused() -> ModelTuiSelection:
    entry = model_entry(AION2, status="failed").model_copy(
        update={"status_reason": "key refused"}
    )
    return ModelTuiSelection(entries=(entry,))


async def test_a_refused_key_reads_the_same_in_the_details() -> None:
    """R4."""
    the_app = app(chosen=_refused)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await _open(pilot)
        said = str(the_app.screen.query_one("#model-text").render())
        assert "Key refused" in said, said
        assert "Not working" not in said, said


async def test_the_d_window_says_key_refused() -> None:
    """R5."""
    the_app = app(chosen=_refused)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await _open(pilot)
        await pilot.press("d")
        await settle(pilot, 8)
        window = the_app.screen.query_one("#md")
        said = " ".join(
            " ".join(str(w.render()) for w in window.query("Static")).split()
        )
        assert "Key refused" in said, said
        assert "FAILED" not in said, said
        assert "Not working" not in said, said


async def test_a_refused_key_on_t_is_said_as_that() -> None:
    """R6."""
    found = replies()
    found[("models", "test")] = json.dumps(
        {"model": AION3, "status": "failed", "reason": "HTTP 401"}
    )
    the_app = app(Backend(by_command=found))
    async with the_app.run_test(size=(120, 34)) as pilot:
        await _open(pilot)
        await _go_to(pilot, the_app, AION3)
        await pilot.press("t")
        await settle(pilot, 20)
        raised = " ".join(n.message for n in the_app._notifications)
        shown = _flat(the_app) + raised
        assert "was added" not in shown, shown
        assert "HTTP 401" not in shown, shown
        assert "Key refused" in str(the_app.screen.query_one("#pnote").render())


async def test_a_long_name_is_whole_at_120() -> None:
    """R7."""

    def chosen() -> ModelTuiSelection:
        return ModelTuiSelection(
            entries=(model_entry(_LONG),), first=("openrouter", _LONG)
        )

    the_app = app(chosen=chosen)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await _open(pilot)
        panel = the_app.screen.query_one("#model-details")
        title = str(panel.border_title)
        body = "".join(str(the_app.screen.query_one("#model-text").render()).split())
        assert _LONG in body or (title == _LONG and len(_LONG) <= 33), (title, body)


def _twenty() -> ModelTuiSelection:
    return ModelTuiSelection(
        entries=tuple(model_entry(f"vendor/model-{n:02d}") for n in range(20))
    )


async def test_the_details_of_a_middle_row_can_be_reached() -> None:
    """R8: PgDn shows them with the cursor where it was; PgUp goes back."""
    the_app = app(chosen=_twenty)
    async with the_app.run_test(size=(80, 24)) as pilot:
        await _open(pilot)
        await pilot.press("down")
        await settle(pilot, 4)
        at = _grid(the_app).cursor_row
        await pilot.press("pagedown")
        await settle(pilot, 8)
        assert _grid(the_app).cursor_row == at
        # Amended 2026-12-06 (OMN-26620 Amendment 22, AC110): full ids, never cut.
        assert _lines(the_app, "╭─ vendor/model-01"), screen_text(the_app)
        assert _lines(the_app, "Context"), screen_text(the_app)
        assert _lines(the_app, "per 1M tokens"), screen_text(the_app)
        await pilot.press("pageup")
        await settle(pilot, 8)
        assert _lines(the_app, "model-01", "$"), screen_text(the_app)
        assert _grid(the_app).cursor_row == at


@pytest.mark.parametrize("gone", ["#mt-rows", "#models"])
@pytest.mark.parametrize("landing", ["usage_read", "_show_selection"])
async def test_a_read_that_lands_without_the_table_does_not_crash(
    landing: str, gone: str
) -> None:
    """A read can finish while the table is being taken down (seen under load
    as NoMatches '#mt-rows' when a test closed the app)."""
    the_app = app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await _open(pilot)
        page = the_app.screen
        await page.query_one(gone).remove()
        getattr(page, landing)()
        await settle(pilot, 4)
