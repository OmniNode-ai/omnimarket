"""OMN-25070: code in an answer sits in the answer's own box (operator, 2026-12-01).

Failure modes:
  C1  a block of code, or code in a line, is drawn on a dark slab of its own.
  C2  with no slab, the code's colours are unreadable on a light theme.
  C3  the code loses its words or its indentation.
"""

from __future__ import annotations

import io

import pytest
from rich.color import Color
from rich.console import Console
from rich.segment import Segment

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from tests.unit.nodes.node_onex_setup_effect import tabs_redesign_support as sup
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _Runner

pytestmark = pytest.mark.unit

_ANSWER = "Use `n % i`:\n\n```python\ndef f(n):\n    return n == 2  # two\n```\n"
_LINES = ["def f(n):", "    return n == 2  # two"]


async def _segments(theme: str) -> list[Segment]:
    app = sup.app(_Runner([]))
    async with app.run_test(size=(140, 40)) as pilot:
        app.theme = theme
        await sup.settle(pilot)
        console = Console(
            file=io.StringIO(), width=80, color_system="truecolor", force_terminal=True
        )
        return list(console.render(cli_tui.answer_renderable(_ANSWER)))


def _bright(color: Color) -> float:
    red, green, blue = color.get_truecolor()
    return (0.299 * red + 0.587 * green + 0.114 * blue) / 255


@pytest.mark.parametrize("theme", ["onex-dark", "onex-light", "dracula"])
async def test_code_has_no_slab(theme: str) -> None:
    """C1."""
    painted = [
        s.text
        for s in await _segments(theme)
        if s.style and s.style.bgcolor and not s.style.bgcolor.is_default
    ]
    assert painted == []


@pytest.mark.parametrize(
    ("theme", "dark"), [("onex-dark", True), ("onex-light", False)]
)
async def test_code_can_be_read_on_the_theme(theme: str, dark: bool) -> None:
    """C2."""
    words = [s for s in await _segments(theme) if s.text.strip()]
    for segment in words:
        if segment.style and segment.style.color and not segment.style.color.is_default:
            level = _bright(segment.style.color)
            assert level > 0.3 if dark else level < 0.75, segment


async def test_the_code_is_whole() -> None:
    """C3."""
    text = "".join(s.text for s in await _segments("onex-dark"))
    assert "n % i" in text
    for line in _LINES:
        assert line in text
