"""OMN-25728: the key-burst tests wait for the screen they expect.

A starved CI runner opens the first screen later than 12 quiet pauses of 10 ms,
so settling on quiet alone returned the main screen and test_fast_keys failed
(Tests Split 10/20). These tests drive the wait with a fake app whose screen
arrives after far more pauses than the quiet window.
"""

from __future__ import annotations

from tests.unit.nodes.node_onex_setup_effect.test_fast_keys import _until_screen


class _Main:
    pass


class _Wanted:
    pass


class _Pilot:
    def __init__(self) -> None:
        self.pauses = 0

    async def pause(self, delay: float | None = None) -> None:
        self.pauses += 1


class _App:
    def __init__(self, pilot: _Pilot, arrives_after: int | None) -> None:
        self._pilot = pilot
        self._arrives_after = arrives_after
        self._main = _Main()
        self._wanted = _Wanted()

    @property
    def screen(self) -> object:
        late = self._arrives_after is not None
        if late and self._pilot.pauses >= (self._arrives_after or 0):
            return self._wanted
        return self._main


async def test_a_screen_that_arrives_after_the_quiet_window_is_waited_for() -> None:
    pilot = _Pilot()
    app = _App(pilot, arrives_after=200)
    assert isinstance(await _until_screen(app, pilot, _Wanted), _Wanted)


async def test_a_screen_that_never_arrives_is_reported_not_hidden() -> None:
    """Positive control: the wait is bounded and returns what is on screen."""
    pilot = _Pilot()
    app = _App(pilot, arrives_after=None)
    assert isinstance(await _until_screen(app, pilot, _Wanted, pauses=50), _Main)
