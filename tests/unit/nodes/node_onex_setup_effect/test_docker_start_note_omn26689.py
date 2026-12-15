"""After Start, /docker says the stack is starting only while it is (OMN-26689).

Failure modes, from the 2026-12-15 AC6 live run on the NUC:
  stale_starting_note   Start's note "The stack is starting." stays under rows that all read Ready,
                        because the note is set after Start's own read and no later read clears it
  note_dropped_early    the fix drops the note while a service is still starting
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _app,
    _Runner,
    _type,
)

pytestmark = pytest.mark.unit

_STATUS = ("stack", "status")
_START = ("stack", "start", "--json")
_STOPPED = (
    '{"stack": [{"name": "postgres", "state": "exited"},'
    ' {"name": "redpanda", "state": "exited"}]}'
)
_RUNNING = (
    '{"stack": [{"name": "postgres", "state": "running"},'
    ' {"name": "redpanda", "state": "running"}]}'
)
_HALF = (
    '{"stack": [{"name": "postgres", "state": "running"},'
    ' {"name": "redpanda", "state": "starting"}]}'
)


class _AfterStart(_Runner):
    """`onex stack status` answers stopped until Start has run, then ``after``."""

    def __init__(self, after: str) -> None:
        super().__init__([], by_command={_START[:2]: '{"ok": true}'})
        self.after = after
        self.started = False

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] == _STATUS:
            self.calls.append(argv)
            self.stdins.append(stdin)
            return 0, self.after if self.started else _STOPPED, ""
        answer = await super().capture(argv, stdin)
        if argv == _START:
            self.started = True
        return answer


@pytest.fixture
def no_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    """The page's 5-second poll is held off; a test runs one poll by hand."""
    from omnimarket.nodes.node_onex_setup_effect import cli_tui

    monkeypatch.setattr(cli_tui, "_DOCKER_POLL_S", 3600.0)


def _starting() -> str:
    return " ".join(tui_design().docker.started.split())


def _page(app) -> str:
    return " ".join(str(app.screen.query_one("#xnote").render()).split())


def _services(app) -> str:
    return str(app.screen.query_one("#docker-services").render())


async def _until(pilot, check, rounds: int = 200) -> bool:
    for _ in range(rounds):
        await pilot.pause()
        if check():
            return True
    return False


async def _start(pilot, app, runner: _AfterStart) -> None:
    await _type(pilot, "/docker")
    await pilot.press("enter")
    assert await _until(pilot, lambda: "Stopped" in _services(app))
    await pilot.press("s")
    assert await _until(pilot, lambda: runner.started)
    assert await _until(pilot, lambda: not app.screen._busy)
    for _ in range(8):
        await pilot.pause()


async def test_the_starting_note_is_not_shown_under_rows_that_are_all_ready(
    no_poll: None,
) -> None:
    runner = _AfterStart(_RUNNING)
    app = _app(runner)
    async with app.run_test(size=(120, 40)) as pilot:
        await _start(pilot, app, runner)
        assert "Starting" not in _services(app)
        assert _services(app).count("Ready") == 2, _services(app)
        assert _starting() not in _page(app), _page(app)


async def test_the_starting_note_stays_while_a_service_starts_and_goes_when_it_is_ready(
    no_poll: None,
) -> None:
    runner = _AfterStart(_HALF)
    app = _app(runner)
    async with app.run_test(size=(120, 40)) as pilot:
        await _start(pilot, app, runner)
        assert _starting() in _page(app), _page(app)
        runner.after = _RUNNING
        app.screen._follow_docker()  # the page's own poll, once
        assert await _until(pilot, lambda: _services(app).count("Ready") == 2)
        for _ in range(8):
            await pilot.pause()
        assert _starting() not in _page(app), _page(app)
