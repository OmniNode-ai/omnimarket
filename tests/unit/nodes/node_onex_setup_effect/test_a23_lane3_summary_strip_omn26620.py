# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 4 (AC116): the summary strip names what it counts.

Seen: "● 2 providers · 1 not working · delegation on · 13 tasks today" counted
models without saying so, and at 80 columns kept the red dot but dropped "1 not
working", so the colour had no words.

Failure modes:
  P4a  the count says "1 not working" (what is not working?), or "1 models".
  P4b  at 80 columns the explaining words are dropped and the dot stays red or amber.
  P4c  the page's about words are kept while a count is dropped, instead of the
       reverse.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiSelection
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    AION2,
    AION3,
    GEMINI,
    LOCAL_URL,
    QWEN,
    app,
    command,
    model_entry,
    offline,
    one,
    start,
    text_in,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(180)]

SIZES = [(80, 24), (120, 34)]
NARROW = SIZES
PAGES = ["config", "model", "delegation"]


def _strip(the_app) -> str:  # type: ignore[no-untyped-def]
    return " ".join(text_in(the_app, one(the_app, "#page-title")).split())


def _chosen(*statuses: str) -> ModelTuiSelection:
    models = (QWEN, AION2, AION3, GEMINI)
    entries = tuple(
        model_entry(
            model,
            provider="local" if at == 0 else "openrouter",
            status=status,
            url=LOCAL_URL if at == 0 else None,
        )
        for at, (model, status) in enumerate(zip(models, statuses, strict=False))
    )
    return ModelTuiSelection(
        entries=entries, first=("local", QWEN), first_url=LOCAL_URL
    )


@pytest.mark.parametrize("size", NARROW)
@pytest.mark.parametrize("page", PAGES)
async def test_one_failed_model_is_named_a_model_and_is_never_dropped(
    size: tuple[int, int], page: str
) -> None:
    """P4a, P4b, P4c: selection() holds one failed and one untested model."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, page)
        strip = _strip(the_app)
        assert "1 model not working" in strip, (size, page, strip)
        assert "1 not working" not in strip.replace("1 model not working", "")


@pytest.mark.parametrize("size", SIZES)
async def test_the_about_words_go_before_a_count_that_is_fine(
    size: tuple[int, int],
) -> None:
    """P4c: at 80 columns the page's own words are dropped to keep the counts."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "config")
        strip = _strip(the_app)
        assert "2 providers" in strip, strip
        if size[0] == 80:
            assert "keys, and the models they give" not in strip, strip


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize(
    ("statuses", "words"),
    [
        (("ready", "ready", "untested", "untested"), "2 models not tested"),
        (("ready", "ready", "ready", "untested"), "1 model not tested"),
        (("ready", "failed", "failed", "ready"), "2 models not working"),
    ],
)
async def test_the_plural_is_right(
    size: tuple[int, int], statuses: tuple[str, ...], words: str
) -> None:
    the_app = app(chosen=lambda: _chosen(*statuses))
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "model")
        strip = _strip(the_app)
        assert words in strip, (size, strip)


async def test_nothing_to_explain_nothing_added() -> None:
    """Positive control: all ready, the strip counts models and says nothing amber."""
    the_app = app(chosen=lambda: _chosen("ready", "ready", "ready", "ready"))
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, "model")
        strip = _strip(the_app)
        assert "4 models" in strip, strip
        assert "not working" not in strip, strip


# The strip itself, with parts made to fit badly --------------------------------


def _head_text(width: int, parts: list[tuple[str, str]], tone: str, about: str) -> str:
    from textual.app import App, ComposeResult

    from omnimarket.nodes.node_onex_setup_effect.cli_shell import PageHead

    class Bare(App[None]):
        def compose(self) -> ComposeResult:
            yield PageHead("Providers", about, lambda: (tone, parts))

    async def run() -> str:
        bare = Bare()
        async with bare.run_test(size=(width, 8)) as pilot:
            await pilot.pause()
            await pilot.pause()
            return " ".join(
                line.text.strip() for line in bare.screen._compositor.render_strips()
            ).strip()

    import asyncio

    return asyncio.run(run())


PARTS = [
    ("2 providers", "muted"),
    ("1 model not working", "error"),
    ("delegation on", "success"),
    ("13 tasks today", "muted"),
]


@pytest.mark.parametrize("width", [34, 36, 46, 60, 80])
def test_the_words_that_explain_the_dot_are_never_the_ones_dropped(width: int) -> None:
    """P4b: with the dot red, "1 model not working" is on the strip at any width
    where anything is; the counts that are fine go first."""
    said = _head_text(width, PARTS, "error", "keys, and the models they give")
    assert "1 model not working" in said, (width, said)
    if width < 60:  # no room for "2 providers" as well: it is the one left out
        assert "13 tasks today" not in said


def test_the_about_words_go_before_any_count() -> None:
    wide = _head_text(84, PARTS, "error", "keys, and the models they give")
    assert "13 tasks today" in wide, wide
    assert "keys, and the" not in wide, wide
    roomy = _head_text(120, PARTS, "error", "keys, and the models they give")
    assert "keys, and the models they give" in roomy
    assert "13 tasks today" in roomy
