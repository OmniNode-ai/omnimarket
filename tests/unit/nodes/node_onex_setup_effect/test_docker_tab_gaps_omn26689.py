"""The /docker tab's AC4 clauses a 2026-12-15 review found weakly checked (OMN-26689).

Failure modes, from that review:
  refresh_discarded     Start or Stop re-reads the stack status but the panel keeps the old rows (AC4)
  stop_refresh_unproven the read after Stop is the page's 5-second poll, not Stop's own refresh (AC4)
"""

from __future__ import annotations

import pytest

from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _app,
    _Runner,
    _type,
)

pytestmark = pytest.mark.unit

_STATUS = ("stack", "status")
_START = ("stack", "start", "--json")
_STOP = ("stack", "stop", "--json")
_STOPPED = (
    '{"stack": [{"name": "postgres", "state": "exited"},'
    ' {"name": "redpanda", "state": "exited"}]}'
)
_RUNNING = (
    '{"stack": [{"name": "postgres", "state": "running"},'
    ' {"name": "redpanda", "state": "running"}]}'
)


class _AfterRunner(_Runner):
    """`onex stack status` answers ``before`` until ``action`` has run, then ``after``."""

    def __init__(self, before: str, after: str, action: tuple[str, ...]) -> None:
        super().__init__([], by_command={action[:2]: '{"ok": true}'})
        self._before, self._after, self._action = before, after, action
        self.done = False

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] == _STATUS:
            self.calls.append(argv)
            self.stdins.append(stdin)
            return 0, self._after if self.done else self._before, ""
        answer = await super().capture(argv, stdin)
        if argv == self._action:
            self.done = True
        return answer


def _services(app) -> str:
    return str(app.screen.query_one("#docker-services").render())


def _shows(shown: str, name: str, state: str) -> bool:
    return any(name in line and state in line for line in shown.splitlines())


async def _until(pilot, check, rounds: int = 200) -> bool:
    for _ in range(rounds):
        await pilot.pause()
        if check():
            return True
    return False


@pytest.fixture
def no_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    """The page's 5-second poll (OMN-27473) is held off, so a changed row can only
    come from the read Start or Stop makes itself."""
    from omnimarket.nodes.node_onex_setup_effect import cli_tui

    monkeypatch.setattr(cli_tui, "_DOCKER_POLL_S", 3600.0)


async def test_ac4_the_rows_change_to_ready_after_start(no_poll: None) -> None:
    runner = _AfterRunner(_STOPPED, _RUNNING, _START)
    app = _app(runner)
    async with app.run_test(size=(120, 40)) as pilot:
        await _type(pilot, "/docker")
        await pilot.press("enter")
        assert await _until(
            pilot, lambda: _shows(_services(app), "Database", "Stopped")
        )
        await pilot.press("s")
        assert await _until(pilot, lambda: runner.done)
        assert await _until(
            pilot,
            lambda: (
                _shows(_services(app), "Database", "Ready")
                and _shows(_services(app), "Message server", "Ready")
            ),
        ), _services(app)
        assert "Stopped" not in _services(app)


async def test_ac4_the_rows_change_to_stopped_after_stop(no_poll: None) -> None:
    runner = _AfterRunner(_RUNNING, _STOPPED, _STOP)
    app = _app(runner)
    async with app.run_test(size=(120, 40)) as pilot:
        await _type(pilot, "/docker")
        await pilot.press("enter")
        assert await _until(pilot, lambda: _shows(_services(app), "Database", "Ready"))
        await pilot.press("s")
        for _ in range(8):
            await pilot.pause()
        await pilot.press("tab", "enter")  # AC40: stopping asks first
        assert await _until(pilot, lambda: runner.done)
        assert await _until(
            pilot,
            lambda: (
                _shows(_services(app), "Database", "Stopped")
                and _shows(_services(app), "Message server", "Stopped")
            ),
        ), _services(app)
        assert "Ready" not in _services(app)
