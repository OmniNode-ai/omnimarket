# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
# Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the command is /config or /model; /providers and /models are no longer commands.
"""Providers: name, status, list and Last test (OMN-26620 AC67, AC68, AC69, AC72).

The operator 2026-12-04: "rename just config tab to Providers"; "this not needed
/providers"; "hot keys use should be standard and terminology also standard";
and, on the mockups, "do it in best way with proper space".

Failure modes:
  P1  the tab or page title still says Config, or /config stops opening the page.
  P2  a /providers command appears.
  P3  a provider shows green while one of its models fails or is untested, or a
      refused key reads as one broken model.
  P4  the Details do not name a failing model, give a raw cause, or offer no fix.
  P5  status is not the last column.
  P6  Local Provider is listed twice, or an available row says "not added".
  P7  Last test does not move when one of the provider's models is tested.
  P8  at 120x34 or 80x24 text is cut, or a model shares its line.
  P9  the panels, page head and hint line are not spaced.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiSelection
from omnimarket.nodes.node_onex_setup_effect.cli_usage import _tests as read_tests
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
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
    one,
    panels,
    replies,
    screen_lines,
    screen_text,
    settle,
    start,
    text_in,
    usage,
)
from tests.unit.nodes.node_onex_setup_effect.selection_screen_support import (
    lines_of,
    same_colour,
    span_of,
    text_of,
    token,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

WIDE, NARROW = (120, 34), (80, 24)
_RAW = "HTTP 400 from https://192.0.2.10/v1: Traceback (most recent call last)"


def _chosen(
    *statuses: str, reason: str | None = None
) -> Callable[[], ModelTuiSelection]:
    """OpenRouter's models in these states, and one ready local model."""
    names = (GEMINI, AION3, AION2)

    def made() -> ModelTuiSelection:
        entries = [model_entry(QWEN, provider="local", url=LOCAL_URL)]
        for name, status in zip(names, statuses, strict=False):
            entry = model_entry(name, status=status)
            if status == "failed":
                entry = entry.model_copy(update={"status_reason": reason})
            entries.append(entry)
        return ModelTuiSelection(entries=tuple(entries), first=("local", QWEN))

    return made


def _row(the_app, key: str) -> list[str]:
    table = one(the_app, "#providers")
    return [str(cell).strip() for cell in table.get_row(key)]


def _keys(the_app) -> list[str]:
    return [str(key.value) for key in one(the_app, "#providers").rows]


def _details(the_app) -> str:
    return text_in(the_app, one(the_app, "#details-panel"))


async def _go_to(pilot, the_app, key: str) -> None:
    table = one(the_app, "#providers")
    table.move_cursor(row=_keys(the_app).index(key))
    table.focus()
    await settle(pilot)


@pytest.mark.parametrize("size", [WIDE, NARROW])
async def test_tab_says_providers(size: tuple[int, int]) -> None:
    """P1: the tab row and the page title."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "config")
        lines = screen_lines(the_app)
        assert "Providers" in lines[1], lines[1]
        assert "Config" not in lines[1], lines[1]
        assert "Models" in lines[1], lines[1]
        title = text_in(the_app, one(the_app, "#page-title"))
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 4): when the strip
        # needs the room, the page's own words go first.
        about = "Providers  keys, and the models they give"
        assert (about in title) == (size == WIDE), title
        assert "Providers" in title, title


async def test_config_command_opens_providers() -> None:
    """P1: /config still opens it."""
    the_app = app()
    async with the_app.run_test(size=WIDE) as pilot:
        await start(pilot)
        await command(pilot, "config")
        assert type(the_app.screen).__name__ == "ProvidersScreen"
        assert "Your providers" in panels(the_app), list(panels(the_app))
        assert "Providers" in text_in(the_app, one(the_app, "#page-title"))


async def test_no_providers_command() -> None:
    """P2: the page is renamed; no command of that name is added.

    Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only):
    Amendment 23 item 23 made /providers the page's command; the ruling takes it
    out again, so this is back to its first form.
    """
    the_app = app()
    async with the_app.run_test(size=WIDE) as pilot:
        await start(pilot)
        await command(pilot, "providers")
        assert type(the_app.screen).__name__ != "ProvidersScreen"
        design = tui_design()
        named = [tuple(s.path) for s in design.shortcuts]
        assert ("providers",) not in [
            *named,
            *design.customer_commands,
            *design.aliases,
        ]
        await pilot.press("escape")
        await command(pilot, "config")
        assert "Providers" in text_in(the_app, one(the_app, "#page-title"))


@pytest.mark.parametrize(
    ("statuses", "reason", "said", "role"),
    [
        (("ready", "ready", "ready"), None, "Ready", "success"),
        (("ready", "untested", "ready"), None, "1 of 3 not tested", "warning"),
        (("ready", "untested", "failed"), None, "1 of 3 not working", "error"),
        (
            ("failed", "failed", "failed"),
            "the provider refused the key (HTTP 401)",
            "Key refused",
            "error",
        ),
    ],
    ids=["all ready", "one untested", "one failing", "key refused"],
)
async def test_provider_status_from_models(
    statuses: tuple[str, ...], reason: str | None, said: str, role: str
) -> None:
    """P3, P4: one status from the models, in its colour, and said again in the
    Details with each failing model, a plain reason and the fix."""
    the_app = app(chosen=_chosen(*statuses, reason=reason))
    async with the_app.run_test(size=WIDE) as pilot:
        await start(pilot)
        await command(pilot, "config")
        await _go_to(pilot, the_app, "openrouter")
        status = _row(the_app, "openrouter")[-1]
        assert status.removeprefix("● ") == said, status
        table = one(the_app, "#providers")
        row = next(r for r in lines_of(the_app, table) if said in text_of(r))
        wanted = token(the_app.theme, role)
        for cell in span_of(row, said):
            if cell.char.strip():
                assert same_colour(cell.fg, wanted), (cell.fg, role)
        details = _details(the_app)
        assert f"● {said}" in details, details
        failing = [
            name.rsplit("/", 1)[-1]
            for name, state in zip((GEMINI, AION3, AION2), statuses, strict=True)
            if state == "failed"
        ]
        flat = " ".join(details.replace("│", " ").split())
        for name in failing:
            assert f"{name}: " in flat, flat
        assert ("t test again" in flat) is bool(failing), flat


@pytest.mark.parametrize(
    ("reason", "plain"),
    [
        (None, "its last test failed."),
        (_RAW, "the provider refused it."),
        ("request timed out after 30s", "it did not answer in time."),
        ("rate_limited: HTTP 429", "the provider was busy."),
    ],
)
async def test_failing_model_has_a_plain_reason(reason: str | None, plain: str) -> None:
    """P4: never the raw cause."""
    the_app = app(chosen=_chosen("ready", "ready", "failed", reason=reason))
    async with the_app.run_test(size=WIDE) as pilot:
        await start(pilot)
        await command(pilot, "config")
        flat = " ".join(_details(the_app).replace("│", " ").split())
        assert f"aion-2.0: {plain} t test again" in flat, flat
        shown = screen_text(the_app)
        for raw in ("HTTP", "Traceback", "192.0.2.10", "429"):
            assert raw not in shown, (raw, shown)


@pytest.mark.parametrize("size", [WIDE, NARROW])
async def test_status_is_last_column(size: tuple[int, int]) -> None:
    """P5: name, models, status; every status starts at one column."""
    the_app = app(chosen=_chosen("ready", "untested", "failed"))
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "config")
        assert _row(the_app, "openrouter") == [
            "OpenRouter",
            "3 models",
            "● 1 of 3 not working",
        ]
        assert _row(the_app, "local") == ["Local Provider", "1 model", "● Ready"]
        listed = text_in(the_app, one(the_app, "#providers-panel")).splitlines()
        rows = [line for line in listed if "●" in line]
        assert len(rows) == 2, listed
        assert len({line.index("●") for line in rows}) == 1, rows
        assert len({line.index(" model") for line in rows}) == 1, rows


async def test_local_model_listed_once() -> None:
    """P6: no "add another server" row; the available ones are names only."""
    the_app = app()
    async with the_app.run_test(size=WIDE) as pilot:
        await start(pilot)
        await command(pilot, "config")
        listed = text_in(the_app, one(the_app, "#providers-panel"))
        assert listed.count("Local Provider") == 1, listed
        assert "add another server" not in listed, listed
        assert "not added" not in listed, listed
        assert not [k for k in _keys(the_app) if k.startswith("add:")]
        assert _row(the_app, "anthropic") == ["Anthropic", "", ""]


def _record(path: Path, model: str, when: datetime) -> None:
    saved = json.loads(path.read_text()) if path.is_file() else {}
    saved[f"connection:{model}"] = [
        {"provider": "openrouter", "model": model, "tested_at": when.isoformat()}
    ]
    path.write_text(json.dumps(saved))


async def test_last_test_updates(tmp_path: Path) -> None:
    """P7: t tests another of the provider's models; Last test moves with it."""
    record = tmp_path / "tests.json"
    noon = datetime.now(UTC).astimezone().replace(hour=12, minute=0, second=0)
    _record(record, GEMINI, noon)

    class Testing(Backend):
        async def capture(
            self, argv: tuple[str, ...], stdin: str | None = None
        ) -> tuple[int, str, str]:
            if argv[:2] == ("models", "test"):
                _record(record, AION3, noon + timedelta(minutes=7))
            return await super().capture(argv, stdin)

    def reading():
        tested_at, _ = read_tests(record)
        return usage().model_copy(update={"tested_at": tested_at})

    said = replies()
    said[("models", "test")] = json.dumps({"status": "passed", "model": AION3})
    the_app = app(Testing(by_command=said), reading=reading)
    async with the_app.run_test(size=WIDE) as pilot:
        await start(pilot)
        await command(pilot, "config")
        await _go_to(pilot, the_app, "openrouter")
        assert "Last test   today 12:00" in _details(the_app), _details(the_app)
        await pilot.press("t")
        await settle(pilot, 30)
        assert "Last test   today 12:07" in _details(the_app), _details(the_app)
        assert "Last check" not in screen_text(the_app)


async def test_details_as_the_picture(monkeypatch: pytest.MonkeyPatch) -> None:
    """The mockup: titled by the provider, its facts, then its models; no
    keys line of its own, and one hint line for the page."""
    # The picture's usage sample records the OpenRouter test on December 4.
    page_clock = Mock(wraps=datetime)
    page_clock.now.return_value = datetime(2026, 12, 4, 12)
    monkeypatch.setattr(cli_tui, "datetime", page_clock)
    the_app = app()
    async with the_app.run_test(size=WIDE) as pilot:
        await start(pilot)
        await command(pilot, "config")
        shown = panels(the_app)
        assert list(shown) == ["Your providers", "OpenRouter"], list(shown)
        assert shown["Your providers"].note == "2"
        flat = " ".join(_details(the_app).replace("│", " ").split())
        for words in (
            "Last test today 09:12",
            "Stored this computer only",
            "Sent to OpenRouter, only for tests",
            "Models",
            # Amended 2026-12-06 (OMN-26620 Amendment 22, AC110): full ids, never cut.
            "● google/gemini-3-flash Ready",
            "● aion-labs/aion-3.0 Not tested",
            "● aion-labs/aion-2.0 Not working",
        ):
            assert words in flat, (words, flat)
        assert "k change key" not in flat, flat
        assert screen_lines(the_app)[-1].strip() == (
            # Amended 2026-12-05 (key audit 6): ctrl+k changes the key.
            "enter models · t test · ctrl+k change key · x remove · esc back · ? keys"
        )
        await _go_to(pilot, the_app, "anthropic")
        assert "Anthropic" in panels(the_app), list(panels(the_app))


@pytest.mark.parametrize("size", [WIDE, NARROW])
async def test_nothing_cut_and_a_line_per_model(size: tuple[int, int]) -> None:
    """P8: no ellipsis; long names wrap; the Details reach every model."""
    the_app = app(chosen=_chosen("ready", "untested", "failed"))
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "config")
        await _go_to(pilot, the_app, "openrouter")
        seen = screen_text(the_app)
        for _ in range(6):
            await pilot.press("pagedown")
            await settle(pilot, 3)
            seen += "\n" + screen_text(the_app)
        cut = [
            line
            for line in seen.splitlines()
            if "…" in line.replace("sk-or-v1-…", "") and "••" not in line
        ]
        assert not cut, cut
        # Amended 2026-12-06 (OMN-26620 Amendment 22, AC110): full ids, never cut.
        for name in (
            "google/gemini-3-flash",
            "aion-labs/aion-3.0",
            "aion-labs/aion-2.0",
        ):
            own = [
                line
                for line in seen.splitlines()
                if f"● {name} " in line and line.count("●") == 1
            ]
            assert own, (name, seen)


@pytest.mark.parametrize("size", [WIDE, NARROW])
async def test_providers_page_spacing(size: tuple[int, int]) -> None:
    """P9 (AC79)."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "config")
        lines = screen_lines(the_app)
        first = one(the_app, "#providers-panel").region
        second = one(the_app, "#details-panel").region
        title = one(the_app, "#page-title").region
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 40): below 30 rows
        # there is no blank row under the title.
        gap = 1 if size[1] >= 30 else 0
        if gap:
            assert not lines[title.bottom].strip(), lines[title.bottom]
        assert first.y == title.bottom + gap, (first, title)
        if size == WIDE:
            assert second.x == first.right + 1, (first, second)
        else:
            # Amended 2026-12-23 (OMN-26620 AC192): at 80x24 the blank rows between
            # and inside the panels go, so all ten providers show.
            assert second.y == first.bottom, (first, second)
        # P9 amended 2026-12-05 ("fit, pairs end together"): the panels end
        # where their words end, above the key line.
        assert second.bottom <= len(lines) - 2, (second, len(lines))
        assert not lines[-2].strip(), lines[-2]
        for panel in (first, second):
            inner = [
                # AC25 amended 2026-12-05: the selected row's bar is in the margin.
                line[panel.x + 1 : panel.right - 1].replace("\u258c", " ")
                for line in lines[panel.y + 1 : panel.bottom - 1]
            ]
            if size == WIDE:
                assert not inner[0].strip(), inner
                assert not inner[-1].strip(), inner
            words = [line for line in inner if line.strip()]
            assert all(line.startswith("  ") for line in words), words
            # The scrollbar takes the cell beside the border, outside the padding.
            assert all(line.rstrip("▁▂▃▄▅▆▇█").endswith("  ") for line in words), words
        listed = text_in(the_app, one(the_app, "#providers-panel")).splitlines()
        if size == WIDE:
            head = next(
                i for i, line in enumerate(listed) if "AVAILABLE TO ADD" in line
            )
            for around in (head - 1, head + 1):
                assert not listed[around].strip(" │"), listed
