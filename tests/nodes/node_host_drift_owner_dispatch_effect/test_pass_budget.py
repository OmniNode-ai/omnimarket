# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A pass spends a declared budget on briefs and placements, and a lane it has no time for waits for the next pass (OMN-24239).

2026-12-18 on two lab hosts: every pass since 16:00 local ended exit 143, the unit's 600 s limit. One pass checks a brief
for each open item in series, and each brief runs four commands that were each given 240 s, so two or three items outran
the unit; the pass was killed with a lane already started and unrecorded, and the next pass dispatched the cause again.

Failing controls: a pass whose first briefs take the whole budget checks no further brief, places no lane for it, is not a
failure (exit 0) and records nothing for it; a lane started before the unit's end is on the record the moment it starts;
no brief command is given more time than the pass has left.

A pass also starts no more lanes than the overlay's ``max_lanes_per_pass`` (OMN-28112): the causes past it are
deferred and unrecorded, a later pass places them, and an overlay that names the failed-unit record names the limit.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_host_drift_owner_dispatch_effect.adapters.runtime_adapters import (
    LaneBriefPreparer,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.models import (
    ModelDriftOpenItem,
    ModelDriftOwnerRequest,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.overlay import (
    ModelDriftOwnerOverlay,
)

from .support import NOW, causes, item, overlay, rig

pytestmark = pytest.mark.unit


def _three_items() -> tuple[ModelDriftOpenItem, ...]:
    return tuple(item(key=f"env-file:host-env-{n}") for n in range(3))


def test_a_lane_the_pass_has_no_time_for_is_deferred_not_refused_or_recorded() -> None:
    now = [NOW]
    used = overlay().model_copy(update={"pass_budget_seconds": 500})
    r = rig(_three_items(), changed=used)
    r.handler._clock = lambda: now[0]
    r.briefs.on_prepare = lambda: now.__setitem__(0, now[0] + timedelta(seconds=300))

    result = r.handler.handle(ModelDriftOwnerRequest(dry_run=False))

    assert len(result.lanes) == 3
    assert [lane.started for lane in result.lanes] == [True, True, False]
    assert [lane.deferred for lane in result.lanes] == [False, False, True]
    assert r.briefs.budgets == [500, 200]
    third = result.lanes[2]
    assert third.brief_checked is False
    assert "deferred" in third.detail
    assert third.cause_key not in r.record.load()


def test_a_started_lane_is_recorded_before_the_pass_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saves: list[dict[str, str]] = []
    r = rig(_three_items())
    original = r.record.save

    def spy(record: dict[str, str]) -> None:
        saves.append(dict(record))
        original(record)

    monkeypatch.setattr(r.record, "save", spy)
    r.handler.handle(ModelDriftOwnerRequest(dry_run=False))

    assert [len(causes(s)) for s in saves[:3]] == [1, 2, 3]


def test_a_deferred_lane_does_not_fail_the_pass(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_host_drift_owner_dispatch_effect import (
        runtime_host_drift_owner_dispatch as runtime,
    )

    now = [NOW]
    used = overlay().model_copy(update={"pass_budget_seconds": 100})
    r = rig(_three_items(), changed=used)
    r.handler._clock = lambda: now[0]
    r.briefs.on_prepare = lambda: now.__setitem__(0, now[0] + timedelta(seconds=300))
    monkeypatch.setattr(runtime, "load_overlay", lambda: used)
    monkeypatch.setattr(runtime, "build_handler", lambda *_args, **_kw: r.handler)

    code = runtime.main(["--omni-home", "/example", "--state-dir", "/example/state"])

    out = capsys.readouterr().out
    assert code == 0
    assert "LANE deferred" in out
    assert "LANE started" in out


class _Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def _preparer(tmp_path: Path, run: Any, clock: _Clock) -> LaneBriefPreparer:
    return LaneBriefPreparer(
        tmp_path / "briefs",
        tmp_path / "plugin",
        overlay().brief,
        model="sonnet",
        ticket="OMN-1",
        environ={"EXAMPLE_LEDGER_PATH": "/example/ledger.md"},
        run=run,
        monotonic=clock,
    )


def test_no_brief_command_is_given_more_time_than_the_pass_has_left(
    tmp_path: Path,
) -> None:
    clock = _Clock()
    given: list[float] = []

    def run(argv: list[str], **kwargs: Any) -> CompletedProcess[str]:
        given.append(kwargs["timeout"])
        clock.t += 60
        return CompletedProcess(argv, 0, "ok\nROUTE: band=B3\n3a", "")

    prepared = _preparer(tmp_path, run, clock).prepare(
        lane="x", name="b.md", text="t", budget_seconds=100
    )

    assert given == [100, 40]
    assert prepared.deferred is True
    assert prepared.passed is False
    assert "pass budget" in prepared.detail


def test_a_command_cut_by_the_budget_defers_the_brief_and_one_the_budget_did_not_cut_does_not(
    tmp_path: Path,
) -> None:
    def run(argv: list[str], **kwargs: Any) -> CompletedProcess[str]:
        raise TimeoutExpired(argv, kwargs["timeout"])

    preparer = _preparer(tmp_path, run, _Clock())
    cut = preparer.prepare(lane="x", name="b.md", text="t", budget_seconds=30)
    whole = preparer.prepare(lane="x", name="b.md", text="t")

    assert cut.deferred is True
    assert whole.deferred is False
    assert "timed out" in whole.detail


def test_the_example_overlay_declares_a_budget_inside_the_units_limit() -> None:
    assert 0 < overlay().pass_budget_seconds < 600


def _limited(limit: int | None) -> ModelDriftOwnerOverlay:
    return overlay().model_copy(update={"max_lanes_per_pass": limit})


def test_a_pass_starts_no_more_lanes_than_the_limit_and_later_passes_place_the_rest() -> (
    None
):
    r = rig(_three_items(), changed=_limited(2))

    first = r.handler.handle(ModelDriftOwnerRequest(dry_run=False))

    assert [lane.started for lane in first.lanes] == [True, True, False]
    third = first.lanes[2]
    assert third.deferred is True
    assert "limit of 2" in third.detail
    assert third.cause_key not in r.record.load()
    assert len(r.briefs.budgets) == 2

    second = r.handler.handle(ModelDriftOwnerRequest(dry_run=False))

    assert [lane.cause_key for lane in second.lanes] == [third.cause_key]
    assert second.lanes[0].started is True


def test_a_dry_run_shows_the_same_limit() -> None:
    r = rig(_three_items(), changed=_limited(1))

    result = r.handler.handle(ModelDriftOwnerRequest(dry_run=True))

    assert [lane.deferred for lane in result.lanes] == [False, True, True]


def test_a_lane_that_did_not_start_does_not_use_up_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    r = rig(_three_items(), changed=_limited(1))
    place = r.runner.place
    calls: list[tuple[str, ...]] = []

    def first_refused(argv: tuple[str, ...]) -> Any:
        calls.append(argv)
        outcome = place(argv)
        if len(calls) == 1:
            return outcome.model_copy(update={"started": False})
        return outcome

    monkeypatch.setattr(r.runner, "place", first_refused)

    result = r.handler.handle(ModelDriftOwnerRequest(dry_run=False))

    assert [lane.started for lane in result.lanes] == [False, True, False]
    assert [lane.deferred for lane in result.lanes] == [False, False, True]


def test_an_overlay_without_a_limit_starts_every_lane() -> None:
    r = rig(_three_items(), changed=_limited(None))

    result = r.handler.handle(ModelDriftOwnerRequest(dry_run=False))

    assert [lane.started for lane in result.lanes] == [True, True, True]


@pytest.mark.parametrize("limit", [None, 0])
def test_an_overlay_naming_the_failed_unit_record_needs_a_limit_of_one_or_more(
    limit: int | None,
) -> None:
    document = overlay().model_dump()
    assert document["failed_units_path"]
    document["max_lanes_per_pass"] = limit

    with pytest.raises(ValidationError, match="max_lanes_per_pass"):
        ModelDriftOwnerOverlay.model_validate(document)


def test_an_overlay_without_the_failed_unit_record_needs_no_limit() -> None:
    document = overlay().model_dump()
    document["failed_units_path"] = ""
    del document["max_lanes_per_pass"]

    assert ModelDriftOwnerOverlay.model_validate(document).max_lanes_per_pass is None
