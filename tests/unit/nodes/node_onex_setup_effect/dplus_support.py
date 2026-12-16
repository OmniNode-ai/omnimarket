# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Fixtures and screen readers for the D+ redesign tests (OMN-26620 AC22-AC31).

The sample data is the approved mockups' own (records/evidence/OMN-26620/dplus),
so a page drawn from it can be compared with its picture region by region. The
backend is a stub: no test runs a command, reads this machine or reaches the
network.

The widgets the tests name are the redesign's contract:
``#tab-bar``, ``#tab-<section>`` and ``#tab-who``; ``#page-title``;
``#hint``; panels with the class ``dp-panel`` and a border title; toasts with
the class ``dp-toast`` and one of ``-success -info -warning -error``; and the
job chip ``#job-chip``.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import threading
from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widget import Widget

from omnimarket.models.model_catalog_entry import ModelCatalogEntry
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    ModelTuiSelection,
    ModelTuiStatus,
    OnexTui,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_usage import (
    ModelTuiUsage,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _root,
    _Runner,
    stack_cli,
)

SECTIONS = ("config", "model", "delegation", "dashboard", "docker", "settings")
THEMES = ("onex-dark", "onex-light")
SIZES = ((140, 40), (100, 30), (80, 24))
QWEN = "Qwen3.8-27B"
AION2 = "aion-labs/aion-2.0"
AION3 = "aion-labs/aion-3.0"
GEMINI = "google/gemini-3-flash"
LOCAL_URL = "http://127.0.0.1:8000"
SAVED = ("0.38", "0.71", "0.47", "0.92", "0.27", "0.58", "0.79")
TASKS = (4, 7, 5, 9, 3, 6, 8)
RECENT = (
    ("16:38", "add a function and its check", QWEN, "0.08"),
    ("15:02", "compare two config layouts", GEMINI, "0.10"),
    ("14:20", "add type hints to a module", QWEN, "0.08"),
    ("13:05", "explain a regular expression", QWEN, "0.11"),
    ("11:47", "draft a commit message", QWEN, "0.07"),
)


def model_entry(
    model: str,
    *,
    provider: str = "openrouter",
    status: str = "ready",
    price_in: str = "0",
    price_out: str = "0",
    url: str | None = None,
) -> ModelCatalogEntry:
    return ModelCatalogEntry(
        provider=provider,
        provider_label="Local" if provider == "local" else "OpenRouter",
        model_id=model,
        display_name=model,
        deployment="local" if provider == "local" else "cloud",
        context_tokens=131_000,
        input_usd_per_million=Decimal(price_in),
        output_usd_per_million=Decimal(price_out),
        status=status,
        server_url=url,
    )


def selection(*, first_name: str = QWEN) -> ModelTuiSelection:
    """The mockup's four models, the local one tried first."""
    return ModelTuiSelection(
        entries=(
            model_entry(first_name, provider="local", url=LOCAL_URL),
            model_entry(AION2, status="failed", price_in="0.80", price_out="1.60"),
            model_entry(AION3, status="untested", price_in="3.00", price_out="6.00"),
            model_entry(GEMINI, price_in="0.08", price_out="0.30"),
        ),
        first=("local", first_name),
        first_url=LOCAL_URL,
    )


def usage(*, task_title: str | None = None) -> ModelTuiUsage:
    """Seven measured days and five recent tasks: 42 tasks, $4.12 saved."""
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_usage import (
        ModelTuiDay,
        ModelTuiModelUse,
        ModelTuiTask,
    )

    today = date(2026, 12, 4)
    days = []
    for offset, (count, saved) in enumerate(zip(TASKS, SAVED, strict=True)):
        days.append(
            ModelTuiDay(
                day=today - timedelta(days=6 - offset),
                tasks=count,
                tokens=count * 1000,
                spent_usd=Decimal("0.01") * count,
                saved_usd=Decimal(saved),
                by_model=(
                    ModelTuiModelUse(
                        model=QWEN,
                        tasks=count,
                        tokens=count * 1000,
                        spent_usd=Decimal("0"),
                        saved_usd=Decimal(saved),
                    ),
                ),
            )
        )
    recent = tuple(
        ModelTuiTask(
            at=datetime(2026, 12, 4, *map(int, clock.split(":"))).astimezone(),
            title=task_title if task_title and not at else title,
            model=model,
            ok=True,
            saved_usd=Decimal(saved),
        )
        for at, (clock, title, model, saved) in enumerate(RECENT)
    )
    return ModelTuiUsage(
        # Delegation's order: a model not yet tested is not skipped.
        order=(QWEN, AION3, GEMINI),
        days=tuple(days),
        recent=recent,
        handled_today=8,
        kept_today=5,
        dashboard_since=datetime(2026, 12, 4, 8, 55).astimezone(),
        tested_at={"openrouter": datetime(2026, 12, 4, 9, 12).astimezone()},
    )


def no_usage() -> ModelTuiUsage:
    """A machine that has measured nothing."""
    return ModelTuiUsage()


DOCTOR = json.dumps(
    {
        "total": 4,
        "passed": 3,
        "failed": 1,
        "checks": [
            {"name": "python", "status": "healthy", "message": "version 3.12"},
            {"name": "sign-in", "status": "healthy", "message": "signed in"},
            {"name": "delegation", "status": "healthy", "message": "on"},
            {"name": "local-model", "status": "unhealthy", "message": "no answer"},
        ],
    }
)
DASHBOARD_RUNNING = json.dumps(
    {
        "status": "success",
        "evidence": {"url": "http://127.0.0.1:8765", "pid": "4242"},
    }
)
STACK_STOPPED = json.dumps(
    {
        "stack": [
            {"name": "postgres", "state": "exited"},
            {"name": "redpanda", "state": "exited"},
        ]
    }
)


def replies() -> dict[tuple[str, ...], str]:
    return {
        ("dashboard", "status"): DASHBOARD_RUNNING,
        ("dashboard", "start"): DASHBOARD_RUNNING,
        ("dashboard", "stop"): json.dumps({"status": "success"}),
        ("stack", "status"): STACK_STOPPED,
        ("doctor", "--json"): DOCTOR,
        ("doctor",): DOCTOR,
        # Claude Code is there; no status line, so the app's own state stands.
        ("delegation", "status"): json.dumps({"claude_code": "ready"}),
        ("models", "test"): json.dumps({"status": "passed", "model": AION3}),
        ("delegation", "on"): json.dumps({"status": "on"}),
        ("delegation", "off"): json.dumps({"status": "off"}),
    }


class Backend(_Runner):
    """The stub runner, able to fail chosen commands and to take a while."""

    def __init__(
        self,
        *,
        fail: tuple[tuple[str, ...], ...] = (),
        by_command: dict[tuple[str, ...], str] | None = None,
        delay: float = 0.0,
        lines: list[str] | None = None,
    ) -> None:
        super().__init__(lines or [], by_command=by_command or replies())
        self.fail = fail
        self.delay = delay

    def _code_for(self, argv: tuple[str, ...]) -> int:
        return int(any(argv[: len(head)] == head for head in self.fail))

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        import asyncio

        if self.delay:
            await asyncio.sleep(self.delay)
        self.calls.append(argv)
        self.stdins.append(stdin)
        code = self._code_for(argv)
        if code:
            return code, "", "the provider refused it"
        if argv[:2] == ("stack", "start") and argv[:2] not in self._by_command:
            return await stack_cli(argv)
        text = self._by_command.get(argv[:2], self._by_command.get(argv[:1], ""))
        return 0, text, ""

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        code, out, err = await self.capture(argv, stdin)
        for line in (out or "").splitlines() or self._lines:
            emit(line)
        if err:
            emit(err)
        return code


_STACK_CLI_LOCK = threading.Lock()


class StackCliBackend(Backend):
    """A runner whose ``onex stack ...`` commands are the real cli_stack commands, run
    in-process with nothing about Docker stubbed here (the test patches the engine and
    compose where it needs to). A thread, because a command runs its own event loop."""

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:1] != ("stack",):
            return await super().capture(argv, stdin)
        import asyncio

        from click.testing import CliRunner

        from omnimarket.nodes.node_onex_setup_effect import cli_stack

        self.calls.append(argv)
        self.stdins.append(stdin)

        def invoke() -> tuple[int, str, str]:
            # CliRunner swaps sys.stdout for the whole process: one command at a time.
            with _STACK_CLI_LOCK:
                result = CliRunner().invoke(
                    cli_stack.stack_group, list(argv[1:]), input=stdin
                )
            return result.exit_code, result.stdout, ""

        return await asyncio.to_thread(invoke)


class ExitsBackend(Backend):
    """A runner that answers chosen commands with a chosen exit code and text, as the
    real onex CLI does (a failed command prints its JSON and exits 1)."""

    def __init__(
        self,
        exits: dict[tuple[str, ...], tuple[int, str]],
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.exits = exits

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] in self.exits:
            self.calls.append(argv)
            self.stdins.append(stdin)
            code, text = self.exits[argv[:2]]
            return code, text, ""
        return await super().capture(argv, stdin)


class FixedSelectionTui(OnexTui):
    """An ``OnexTui`` whose selection read answers from ``chosen``, not the CLI."""

    def __init__(
        self, *, chosen: Callable[[], ModelTuiSelection], **kwargs: Any
    ) -> None:
        super().__init__(**kwargs)
        self._chosen = chosen

    async def load_selection(self) -> ModelTuiSelection:
        self._selection = self._chosen()
        return self._selection


def app(
    backend: Backend | None = None,
    *,
    delegation: str = "hook",
    reading: Callable[[], Any] = usage,
    chosen: Callable[[], ModelTuiSelection] = selection,
    signed_in: bool = True,
) -> OnexTui:
    async def status() -> ModelTuiStatus:
        return ModelTuiStatus(
            model=QWEN,
            models=4,
            delegation=delegation,
            hooks={"prompt_hook": "installed"},
            signed_in=signed_in,
            account="sample.person@example.test" if signed_in else None,
        )

    async def load_usage() -> Any:
        return reading()

    # The reader is injected only where the app takes one, so a build without the
    # redesign still starts and each test fails on what it checks.
    extra: dict[str, Any] = {}
    if "load_usage" in inspect.signature(OnexTui.__init__).parameters:
        extra["load_usage"] = load_usage
    return FixedSelectionTui(
        chosen=chosen,
        root=_root,
        runner=backend or Backend(),
        load_status=status,
        **extra,
    )


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnimarket.handlers.model_catalog import ModelsDevIndex

    index = ModelsDevIndex(
        models={}, fetched_at="2026-12-04T00:00:00+00:00", stale=False, error=None
    )
    monkeypatch.setattr(cli_tui, "_default_index", lambda: index)
    monkeypatch.setattr(cli_tui, "_default_read_server", lambda _base, _models: {})
    monkeypatch.setattr(
        cli_tui, "signed_in_name", lambda: "Sample Person", raising=False
    )
    monkeypatch.setattr(
        cli_tui,
        "settings_view",
        lambda _env, _say: {
            "account": "sample.person@example.test",
            "environment": "dev",
            "dashboard": "dashboard.example.test",
            "environments": ["dev"],
        },
    )


async def settle(pilot: Pilot[int], times: int = 8) -> None:
    for _ in range(times):
        await pilot.pause()


async def until(
    pilot: Pilot[int], reached: Callable[[], bool], seconds: float = 6.0
) -> bool:
    """Pause until ``reached()`` holds or ``seconds`` pass; True when it held.

    A fixed pause reads the screen before a starved timer has fired on a loaded
    runner; this reads it when the thing the test waits for has happened.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while not reached():
        if loop.time() >= deadline:
            return False
        await pilot.pause(0.05)
    return True


async def click_when_shown(
    pilot: Pilot[int], selector: str, seconds: float = 6.0
) -> None:
    """Click ``selector`` once the screen has it; fail by name when it never shows.

    A fixed pause clicks before a starved page has mounted its button on a loaded
    runner and dies with NoMatches; this waits for the button, then clicks it.
    """
    found = await until(pilot, lambda: bool(pilot.app.screen.query(selector)), seconds)
    assert found, f"{selector} never showed on {pilot.app.screen!r}"
    await pilot.click(selector)


async def start(pilot: Pilot[int], theme: str = "onex-dark") -> None:
    await settle(pilot, 4)
    pilot.app.theme = theme
    await settle(pilot, 4)


async def command(pilot: Pilot[int], name: str) -> None:
    """Run ``/name`` as a user types it at the prompt."""
    for key in f"/{name}":
        await pilot.press("slash" if key == "/" else key)
    await pilot.press("enter")
    await settle(pilot, 12)


def screen_lines(the_app: OnexTui) -> list[str]:
    return [s.text for s in the_app.screen._compositor.render_strips()]


def screen_text(the_app: OnexTui) -> str:
    return "\n".join(line.rstrip() for line in screen_lines(the_app))


def text_in(the_app: OnexTui, widget: Widget) -> str:
    """What the screen draws inside ``widget``'s region."""
    region = widget.region
    lines = screen_lines(the_app)
    return "\n".join(
        lines[y][region.x : region.right].rstrip()
        for y in range(region.y, min(region.bottom, len(lines)))
    )


def panels(the_app: OnexTui) -> dict[str, Widget]:
    """The panels shown on the screen on top, by the title in their border."""
    return {
        str(w.border_title): w
        for w in the_app.screen.query(".dp-panel")
        if w.display and w.region.area
    }


def one(the_app: OnexTui, selector: str) -> Widget:
    found = list(the_app.screen.query(selector))
    assert found, f"{selector} is not on {type(the_app.screen).__name__}"
    return found[0]


def toasts(the_app: OnexTui, kind: str = "") -> list[str]:
    """The words of each toast on the screen on top, oldest first."""
    selector = f".dp-toast.-{kind}" if kind else ".dp-toast"
    return [text_in(the_app, w) for w in the_app.screen.query(selector)]
