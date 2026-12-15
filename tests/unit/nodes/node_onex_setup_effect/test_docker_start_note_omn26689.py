"""After Start, /docker says the stack is starting only while it is (OMN-26689).

Failure modes, from the 2026-12-15 AC6 live run on the NUC and its review:
  stale_starting_note   Start's note "The stack is starting." stays under rows that all read Ready,
                        because the note is set after Start's own read and no later read clears it
  stale_last_start      the note goes, but the Last start panel unfolds and says the same sentence
  note_dropped_early    the note goes while a service is still starting, or while a service the
                        design names is missing from the read (its row still says Stopped)
  cause_dropped         a failed start's cause is dropped like the start note
"""

from __future__ import annotations

import json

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
_OK = '{"ok": true}'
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
_ONE_MISSING = '{"stack": [{"name": "postgres", "state": "running"}]}'
_CAUSE = "Docker could not get the stack's images, so check your network and press s."


class _AfterStart(_Runner):
    """`onex stack status` answers stopped until Start has run, then ``after``."""

    def __init__(self, after: str, start: str = _OK) -> None:
        super().__init__([], by_command={_START[:2]: start})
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


def _flat(text: str) -> str:
    return " ".join(text.split())


def _starting() -> str:
    return _flat(tui_design().docker.started)


def _page(app) -> str:
    return _flat(str(app.screen.query_one("#xnote").render()))


def _last(app) -> str:
    """The Last start panel's text while it is shown."""
    panel = app.screen.query_one("#docker-last")
    return _flat(str(panel.render())) if panel.display else ""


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
        # Start did say it: the note was set, then dropped.
        assert _flat(app.docker_note) == _starting()
        assert _services(app).count("Ready") == 2, _services(app)
        assert _starting() not in _page(app), _page(app)
        assert _starting() not in _last(app), _last(app)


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
        assert _starting() not in _last(app), _last(app)


async def test_the_starting_note_stays_while_a_named_service_is_missing_from_the_read(
    no_poll: None,
) -> None:
    runner = _AfterStart(_ONE_MISSING)
    app = _app(runner)
    async with app.run_test(size=(120, 40)) as pilot:
        await _start(pilot, app, runner)
        assert "Stopped" in _services(app), _services(app)
        assert _starting() in _page(app), _page(app)


async def test_a_failed_starts_cause_stays_under_rows_that_are_all_ready(
    no_poll: None,
) -> None:
    runner = _AfterStart(_RUNNING, start=json.dumps({"ok": False, "cause": _CAUSE}))
    app = _app(runner)
    async with app.run_test(size=(120, 40)) as pilot:
        await _start(pilot, app, runner)
        assert _flat(_CAUSE) in _page(app) + " " + _last(app), (_page(app), _last(app))


async def test_the_last_start_panel_settles_when_docker_is_reopened_during_startup(
    no_poll: None,
) -> None:
    runner = _AfterStart(_HALF)
    app = _app(runner)
    async with app.run_test(size=(120, 40)) as pilot:
        await _start(pilot, app, runner)
        assert _starting() in _page(app), _page(app)
        await pilot.press("escape")
        for _ in range(8):
            await pilot.pause()
        await _type(pilot, "/docker")
        await pilot.press("enter")
        assert await _until(pilot, lambda: "Starting" in _services(app))
        runner.after = _RUNNING
        app.screen._follow_docker()  # the reopened page's own poll, once
        assert await _until(pilot, lambda: _services(app).count("Ready") == 2)
        for _ in range(8):
            await pilot.pause()
        assert _starting() not in _page(app) + " " + _last(app), _last(app)


async def test_the_starting_note_stays_while_another_service_read_is_starting(
    no_poll: None,
) -> None:
    extra = (
        '{"stack": [{"name": "postgres", "state": "running"},'
        ' {"name": "redpanda", "state": "running"},'
        ' {"name": "jaeger", "state": "starting"}]}'
    )
    runner = _AfterStart(extra)
    app = _app(runner)
    async with app.run_test(size=(120, 40)) as pilot:
        await _start(pilot, app, runner)
        assert "Starting" in _services(app), _services(app)
        assert _starting() in _page(app), _page(app)
