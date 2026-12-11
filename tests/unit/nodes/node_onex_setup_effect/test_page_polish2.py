"""OMN-26620: a rough edge seen in a real terminal.

* The Delegation tab showed the CLI's own long fix sentence (a shell command and
  advice for a developer) under its Claude Code line.
It was red on the previous head. The printed /metering table this file also
checked is gone (AC48); test_metering_table_fits covers the Usage panel.
"""

from __future__ import annotations

from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiStatus, OnexTui

_RAW_FIX = (
    "Install or repair the packaged delegation hook assets with onex install "
    "omninode-claude and check the selected Claude settings, then retry setup."
)


async def _ready() -> ModelTuiStatus:
    return ModelTuiStatus(model="Qwen3.8-27B", delegation="off", models=1)


async def test_the_delegation_tab_never_shows_the_cli_fix_sentence() -> None:
    app = OnexTui(load_status=_ready)

    async def claude_code() -> tuple[str, str]:
        return ("installed", _RAW_FIX)

    app.claude_code = claude_code
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        await pilot.press(*"/delegation", "enter")
        for _ in range(4):
            await pilot.pause()
        screen_text = "\n".join(
            "".join(segment.text for segment in strip)
            for strip in app.screen._compositor.render_strips()
        )
    assert "onex install" not in screen_text
    assert "packaged delegation hook assets" not in screen_text
