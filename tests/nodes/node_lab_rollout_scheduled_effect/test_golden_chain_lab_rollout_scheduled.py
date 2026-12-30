# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden and error chains for the lab rollout scheduled effect handler."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.models.lab_rollout.model_lab_rollout_decision import (
    ModelRoll,
    ModelWorkloadImage,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_lab_rollout_scheduled import (
    HandlerLabRolloutScheduled,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    EnumRolloutVerdict,
    ModelDeploymentReadiness,
    ModelLabRolloutSettings,
    ModelRolloutCheck,
    ModelRolloutStatusRow,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.protocols.protocol_lab_rollout_ports import (
    LabRolloutPorts,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 15, 6, 0, tzinfo=UTC)
NODE = "node_lab_rollout_scheduled_effect"
REPO = Path(__file__).resolve().parents[3]


def tick(at: datetime) -> ModelRuntimeTick:
    return ModelRuntimeTick(
        now=at,
        tick_id=uuid4(),
        sequence_number=1,
        scheduled_at=at,
        correlation_id=uuid4(),
        scheduler_id="runtime-fixture",
        tick_interval_ms=1000,
    )


SETTINGS = ModelLabRolloutSettings(
    job_id="lab_rollout",
    run_interval_seconds=300,
    grace_seconds=60,
    namespace="lab-dev",
    max_age_hours=24,
)


# ---------------------------------------------------------------------------
# Fake ports
# ---------------------------------------------------------------------------


class FakeRegistry:
    def __init__(
        self, tags: tuple[str, ...] = (), raises: Exception | None = None
    ) -> None:
        self._tags = tags
        self._raises = raises
        self.calls: list[None] = []

    def read_tags(self) -> tuple[str, ...]:
        self.calls.append(None)
        if self._raises is not None:
            raise self._raises
        return self._tags


class FakeWorkloads:
    def __init__(self, images: tuple[ModelWorkloadImage, ...] = ()) -> None:
        self._images = images
        self.calls: list[str] = []
        self.readiness: tuple[ModelDeploymentReadiness, ...] = ()
        self.containers: tuple[Any, ...] = ()

    def converge(self, tag: str, *, leaving: frozenset[str] = frozenset()) -> None:
        """What an apply does: every workload the overlay carries takes the tag; those named stay."""
        self._images = tuple(
            i if i.image in leaving else ModelWorkloadImage(image=i.image, tag=tag)
            for i in self._images
        )

    def read_images(self, namespace: str) -> tuple[ModelWorkloadImage, ...]:
        self.calls.append(namespace)
        return self._images

    def read_runtime_containers(self, namespace: str) -> tuple[Any, ...]:
        return self.containers

    def read_readiness(self, namespace: str) -> tuple[ModelDeploymentReadiness, ...]:
        return self.readiness


class FakeApplier:
    def __init__(
        self,
        *,
        apply_raises: Exception | None = None,
        rollback_raises: Exception | None = None,
        workloads: FakeWorkloads | None = None,
        outside_overlay: frozenset[str] = frozenset(),
    ) -> None:
        self._workloads = workloads
        self._outside = outside_overlay
        self.applied: list[Any] = []
        self.rolled_back: list[Any] = []
        self._apply_raises = apply_raises
        self._rollback_raises = rollback_raises

    def apply(self, roll: Any) -> None:
        if self._apply_raises is not None:
            raise self._apply_raises
        self.applied.append(roll)
        if self._workloads is not None:
            self._workloads.converge(roll.to_tag, leaving=self._outside)

    def roll_back(self, roll: Any) -> None:
        if self._rollback_raises is not None:
            raise self._rollback_raises
        self.rolled_back.append(roll)


class FakeCheck:
    def __init__(
        self,
        *,
        signin_ok: bool = True,
        answer_ok: bool = True,
        detail: str = "",
    ) -> None:
        self._signin_ok = signin_ok
        self._answer_ok = answer_ok
        self._detail = detail
        self.calls: list[str] = []

    def check(self, namespace: str) -> ModelRolloutCheck:
        self.calls.append(namespace)
        return ModelRolloutCheck(
            signin_ok=self._signin_ok,
            answer_ok=self._answer_ok,
            detail=self._detail,
        )


class FakeStatus:
    def __init__(self) -> None:
        self.rows: list[ModelRolloutStatusRow] = []

    def write(self, row: ModelRolloutStatusRow) -> None:
        self.rows.append(row)


@dataclass(frozen=True)
class Rig:
    ports: LabRolloutPorts
    applier: FakeApplier
    status: FakeStatus


def make_ports(
    *,
    tags: tuple[str, ...] = (),
    images: tuple[ModelWorkloadImage, ...] = (),
    apply_raises: Exception | None = None,
    rollback_raises: Exception | None = None,
    signin_ok: bool = True,
    answer_ok: bool = True,
    check_detail: str = "",
    registry_raises: Exception | None = None,
    outside_overlay: frozenset[str] = frozenset(),
) -> Rig:
    registry = FakeRegistry(tags, raises=registry_raises)
    workloads = FakeWorkloads(images)
    applier = FakeApplier(
        apply_raises=apply_raises,
        rollback_raises=rollback_raises,
        workloads=workloads,
        outside_overlay=outside_overlay,
    )
    check = FakeCheck(signin_ok=signin_ok, answer_ok=answer_ok, detail=check_detail)
    status = FakeStatus()
    ports = LabRolloutPorts(
        registry=registry,
        workloads=workloads,
        applier=applier,
        check=check,
        status=status,
    )
    return Rig(ports=ports, applier=applier, status=status)


# ---------------------------------------------------------------------------
# Behaviour 1: No overlay file under the roots
# ---------------------------------------------------------------------------


def test_unbound_settings_return_none_and_log_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    h = HandlerLabRolloutScheduled()
    with caplog.at_level(logging.ERROR):
        assert h.handle(tick(T0)) is None
        assert h.handle(tick(T0 + timedelta(seconds=1))) is None
    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    assert len(errors) == 1
    assert NODE in errors[0].getMessage()


# ---------------------------------------------------------------------------
# Behaviour 2: Interval gating
# ---------------------------------------------------------------------------


def test_tick_inside_interval_returns_none_and_calls_no_port() -> None:
    rig = make_ports(
        tags=("20261215T0524Z-1a2b3c4d",),
        images=(ModelWorkloadImage(image="runtime", tag="20261215T0524Z-1a2b3c4d"),),
    )
    h = HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS)
    assert h.handle(tick(T0)) is not None
    # Second tick 299 s later is inside the 300 s interval
    assert h.handle(tick(T0 + timedelta(seconds=299))) is None
    # Third tick at 300 s runs again
    assert h.handle(tick(T0 + timedelta(seconds=300))) is not None


# ---------------------------------------------------------------------------
# Behaviour 3: Golden path — newer tag available, check passes
# ---------------------------------------------------------------------------


def test_golden_rollout_applies_newer_tag_and_returns_completed() -> None:
    newer = "20261215T0524Z-1a2b3c4d"
    older = "20261214T1906Z-0f0f0f0f"
    rig = make_ports(
        tags=(newer, older),
        images=(ModelWorkloadImage(image="runtime", tag=older),),
    )
    h = HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS)
    event = h.handle(tick(T0))
    assert event is not None
    assert event.outcome == "completed"
    assert event.job_id == "lab_rollout"
    assert len(rig.applier.applied) == 1
    assert len(rig.applier.rolled_back) == 0
    assert len(rig.status.rows) == 1
    row = rig.status.rows[0]
    assert row.from_tag == older
    assert row.to_tag == newer
    assert row.verdict == EnumRolloutVerdict.ROLLED


# ---------------------------------------------------------------------------
# Behaviour 4: Check fails — roll_back called
# ---------------------------------------------------------------------------


def test_golden_check_signin_fails_triggers_rollback() -> None:
    newer = "20261215T0524Z-1a2b3c4d"
    older = "20261214T1906Z-0f0f0f0f"
    rig = make_ports(
        tags=(newer, older),
        images=(ModelWorkloadImage(image="runtime", tag=older),),
        signin_ok=False,
    )
    h = HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS)
    event = h.handle(tick(T0))
    assert event is not None
    assert event.outcome == "failed"
    assert len(rig.applier.applied) == 1
    assert len(rig.applier.rolled_back) == 1
    assert len(rig.status.rows) == 1
    assert rig.status.rows[0].verdict == EnumRolloutVerdict.ROLLED_BACK


def test_golden_check_answer_fails_triggers_rollback() -> None:
    newer = "20261215T0524Z-1a2b3c4d"
    older = "20261214T1906Z-0f0f0f0f"
    rig = make_ports(
        tags=(newer, older),
        images=(ModelWorkloadImage(image="runtime", tag=older),),
        answer_ok=False,
    )
    h = HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS)
    event = h.handle(tick(T0))
    assert event is not None
    assert event.outcome == "failed"
    assert len(rig.applier.applied) == 1
    assert len(rig.applier.rolled_back) == 1
    assert len(rig.status.rows) == 1
    assert rig.status.rows[0].verdict == EnumRolloutVerdict.ROLLED_BACK


# ---------------------------------------------------------------------------
# Behaviour 5: Workload already on newest tag — no roll
# ---------------------------------------------------------------------------


def test_no_roll_when_workload_already_on_newest_tag() -> None:
    newer = "20261215T0524Z-1a2b3c4d"
    rig = make_ports(
        tags=(newer,),
        images=(ModelWorkloadImage(image="runtime", tag=newer),),
    )
    h = HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS)
    event = h.handle(tick(T0))
    assert event is not None
    assert event.outcome == "completed"
    assert len(rig.applier.applied) == 0
    assert len(rig.status.rows) == 0


# ---------------------------------------------------------------------------
# Behaviour 6: registry.read_tags raises — error case
# ---------------------------------------------------------------------------


def test_error_registry_read_raises_reports_failed() -> None:
    rig = make_ports(
        registry_raises=RuntimeError("registry unavailable"),
    )
    h = HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS)
    event = h.handle(tick(T0))
    assert event is not None
    assert event.outcome == "failed"
    assert "registry" in event.detail
    assert len(rig.applier.applied) == 0
    assert len(rig.status.rows) == 1
    assert rig.status.rows[0].verdict == EnumRolloutVerdict.FAILED


# ---------------------------------------------------------------------------
# Behaviour 7: applier.apply raises — error case
# ---------------------------------------------------------------------------


def test_error_apply_raises_triggers_rollback_and_failed_verdict() -> None:
    newer = "20261215T0524Z-1a2b3c4d"
    older = "20261214T1906Z-0f0f0f0f"
    rig = make_ports(
        tags=(newer, older),
        images=(ModelWorkloadImage(image="runtime", tag=older),),
        apply_raises=RuntimeError("apply exploded"),
    )
    h = HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS)
    event = h.handle(tick(T0))
    assert event is not None
    assert event.outcome == "failed"
    assert len(rig.applier.rolled_back) == 1
    assert len(rig.status.rows) == 1
    assert rig.status.rows[0].verdict == EnumRolloutVerdict.FAILED


# ---------------------------------------------------------------------------
# Behaviour 8: ports=None with no binding
# ---------------------------------------------------------------------------


def test_error_ports_none_reports_failed() -> None:
    h = HandlerLabRolloutScheduled(ports=None, settings=SETTINGS)
    event = h.handle(tick(T0))
    assert event is not None
    assert event.outcome == "failed"
    assert "ports" in event.detail


# ---------------------------------------------------------------------------
# Behaviour 9: Stale alarm — running image tag > 24 h old and is newest
# ---------------------------------------------------------------------------


def test_stale_alarm_fires_when_newest_tag_exceeds_max_age() -> None:
    """No roll needed (already on newest) but the newest tag is > 24 h old."""
    newest = "20261214T0559Z-abcdef01"  # built at 2026-12-14T05:59Z
    # T0 is 2026-12-15T06:00Z, so the tag is ~24h1m old
    rig = make_ports(
        tags=(newest,),
        images=(ModelWorkloadImage(image="runtime", tag=newest),),
    )
    h = HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS)
    event = h.handle(tick(T0))
    assert event is not None
    assert event.outcome == "failed"
    assert "alarm" in event.detail


def test_stale_alarm_does_not_fire_at_exactly_24h() -> None:
    """Tag built exactly 24 h before now — no alarm."""
    # T0 = 2026-12-15T06:00Z; 24 h before = 2026-12-14T06:00Z
    newest = "20261214T0600Z-abcdef01"
    rig = make_ports(
        tags=(newest,),
        images=(ModelWorkloadImage(image="runtime", tag=newest),),
    )
    h = HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS)
    event = h.handle(tick(T0))
    assert event is not None
    assert event.outcome == "completed"


def test_stale_alarm_fires_at_24h_plus_1min() -> None:
    """Tag built 24 h + 1 min before now — alarm fires."""
    newest = "20261214T0559Z-abcdef01"  # 24h01m before T0
    rig = make_ports(
        tags=(newest,),
        images=(ModelWorkloadImage(image="runtime", tag=newest),),
    )
    h = HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS)
    event = h.handle(tick(T0))
    assert event is not None
    assert event.outcome == "failed"
    assert "alarm" in event.detail


# ---------------------------------------------------------------------------
# Additional cases: newest picked by build time not string order of sha
# ---------------------------------------------------------------------------


def test_newest_picked_by_build_time_not_string_order() -> None:
    """Tags with same timestamp prefix but different sha: newest by timestamp wins."""
    # "20261215T0524Z-1a2b3c4d" has a later timestamp than "20261214T1906Z-0f0f0f0f"
    # even though "0f0f0f0f" < "1a2b3c4d" as strings
    newer = "20261215T0524Z-1a2b3c4d"
    older = "20261214T1906Z-0f0f0f0f"
    rig = make_ports(
        tags=(newer, older),
        images=(ModelWorkloadImage(image="runtime", tag=older),),
    )
    h = HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS)
    event = h.handle(tick(T0))
    assert event is not None
    assert event.outcome == "completed"
    assert len(rig.applier.applied) == 1
    assert rig.status.rows[0].to_tag == newer


# ---------------------------------------------------------------------------
# Tie by sha8 when timestamps are equal
# ---------------------------------------------------------------------------


def test_tie_by_sha8_when_timestamps_equal() -> None:
    """Two tags with same timestamp: higher sha8 wins."""
    tag_a = "20261215T0524Z-aaaaaaaa"
    tag_b = "20261215T0524Z-bbbbbbbb"
    older = "20261214T1906Z-0f0f0f0f"
    rig = make_ports(
        tags=(tag_a, tag_b, older),
        images=(ModelWorkloadImage(image="runtime", tag=older),),
    )
    h = HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS)
    event = h.handle(tick(T0))
    assert event is not None
    assert event.outcome == "completed"
    assert len(rig.applier.applied) == 1
    # "b" > "a" lexicographically, so tag_b is newest
    assert rig.status.rows[0].to_tag == tag_b


# ---------------------------------------------------------------------------
# Garbage tag ignored
# ---------------------------------------------------------------------------


def test_garbage_tag_in_registry_is_ignored() -> None:
    """A tag that does not parse is silently skipped."""
    valid = "20261215T0524Z-1a2b3c4d"
    older = "20261214T1906Z-0f0f0f0f"
    rig = make_ports(
        tags=(valid, older, "not-a-valid-tag", "garbage"),
        images=(ModelWorkloadImage(image="runtime", tag=older),),
    )
    h = HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS)
    event = h.handle(tick(T0))
    assert event is not None
    assert event.outcome == "completed"
    assert len(rig.applier.applied) == 1
    assert rig.status.rows[0].to_tag == valid


# ---------------------------------------------------------------------------
# Rolls from the oldest running tag
# ---------------------------------------------------------------------------


def test_rolls_from_oldest_running_tag() -> None:
    """When multiple workloads exist, the oldest running tag is the from_tag."""
    newer = "20261215T0524Z-1a2b3c4d"
    mid = "20261214T2200Z-cccccccc"
    oldest = "20261213T1000Z-00000000"
    rig = make_ports(
        tags=(newer, mid, oldest),
        images=(
            ModelWorkloadImage(image="runtime", tag=mid),
            ModelWorkloadImage(image="worker", tag=oldest),
        ),
    )
    h = HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS)
    event = h.handle(tick(T0))
    assert event is not None
    assert event.outcome == "completed"
    assert len(rig.applier.applied) == 1
    assert rig.status.rows[0].from_tag == oldest
    assert rig.status.rows[0].to_tag == newer


# ---------------------------------------------------------------------------
# No roll when no workloads
# ---------------------------------------------------------------------------


def test_no_roll_when_no_workloads_running() -> None:
    newer = "20261215T0524Z-1a2b3c4d"
    rig = make_ports(
        tags=(newer,),
        images=(),
    )
    h = HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS)
    event = h.handle(tick(T0))
    assert event is not None
    assert event.outcome == "completed"
    assert len(rig.applier.applied) == 0
    assert len(rig.status.rows) == 0


# ---------------------------------------------------------------------------
# Absent-from-registry alarm
# ---------------------------------------------------------------------------


def test_alarm_when_running_tag_not_in_registry() -> None:
    """The running image's tag is not found in the registry at all."""
    ghost = "20261210T1200Z-deadbeef"
    rig = make_ports(
        tags=(),
        images=(ModelWorkloadImage(image="runtime", tag=ghost),),
    )
    h = HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS)
    event = h.handle(tick(T0))
    assert event is not None
    assert event.outcome == "failed"
    assert "alarm" in event.detail


# ---------------------------------------------------------------------------
# Both alarms on one image (stale + absent)
# ---------------------------------------------------------------------------


def test_both_alarms_on_one_image() -> None:
    """A tag that is both stale (> 24 h) and absent from the registry."""
    ghost_stale = "20261213T0500Z-5ca1ed00"  # > 24 h old and not in registry
    rig = make_ports(
        tags=(),
        images=(ModelWorkloadImage(image="runtime", tag=ghost_stale),),
    )
    h = HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS)
    event = h.handle(tick(T0))
    assert event is not None
    assert event.outcome == "failed"
    assert "alarm" in event.detail


# ---------------------------------------------------------------------------
# Behaviour 7: a workload outside the overlay holds the roll (OMN-27834)
# ---------------------------------------------------------------------------


def test_a_workload_the_overlay_does_not_carry_fails_the_run_and_holds_the_roll() -> (
    None
):
    newer = "20261215T0524Z-1a2b3c4d"
    older = "20261214T1906Z-0f0f0f0f"
    rig = make_ports(
        tags=(newer, older),
        images=(
            ModelWorkloadImage(image="runtime", tag=older),
            ModelWorkloadImage(image="delegation", tag=older),
        ),
        outside_overlay=frozenset({"delegation"}),
    )
    h = HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS)
    first = h.handle(tick(T0))
    assert first is not None
    assert first.outcome == "failed"
    assert "outside the overlay" in first.detail
    assert [r.verdict for r in rig.status.rows] == [EnumRolloutVerdict.FAILED]
    second = h.handle(tick(T0 + timedelta(seconds=300)))
    assert second is not None
    assert second.outcome == "failed"
    assert len(rig.applier.applied) == 1
    assert len(rig.status.rows) == 1


def test_a_held_roll_is_applied_again_when_a_newer_tag_arrives() -> None:
    newer = "20261215T0524Z-1a2b3c4d"
    older = "20261214T1906Z-0f0f0f0f"
    newest = "20261215T1124Z-2b3c4d5e"
    registry_tags = [newer, older]
    rig = make_ports(
        tags=(newer, older),
        images=(
            ModelWorkloadImage(image="runtime", tag=older),
            ModelWorkloadImage(image="delegation", tag=older),
        ),
        outside_overlay=frozenset({"delegation"}),
    )
    h = HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS)
    h.handle(tick(T0))
    registry = rig.ports.registry
    assert isinstance(registry, FakeRegistry)
    registry._tags = (newest, *registry_tags)
    h.handle(tick(T0 + timedelta(seconds=300)))
    assert [r.to_tag for r in rig.applier.applied] == [newer, newest]


def test_a_converged_roll_is_not_held() -> None:
    newer = "20261215T0524Z-1a2b3c4d"
    older = "20261214T1906Z-0f0f0f0f"
    rig = make_ports(
        tags=(newer, older),
        images=(ModelWorkloadImage(image="runtime", tag=older),),
    )
    h = HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS)
    event = h.handle(tick(T0))
    assert event is not None
    assert event.outcome == "completed"
    assert [r.verdict for r in rig.status.rows] == [EnumRolloutVerdict.ROLLED]
    again = h.handle(tick(T0 + timedelta(seconds=300)))
    assert again is not None
    assert "no roll" in again.detail
    assert len(rig.applier.applied) == 1


class FakeHold:
    """A hold that outlives the handler, as the file under a host tick's state directory does."""

    def __init__(self) -> None:
        self.roll: ModelRoll | None = None

    def read(self) -> ModelRoll | None:
        return self.roll

    def write(self, roll: ModelRoll | None) -> None:
        self.roll = roll


def test_the_hold_outlives_the_handler_so_a_fresh_process_does_not_apply_again() -> (
    None
):
    newer = "20261215T0524Z-1a2b3c4d"
    older = "20261214T1906Z-0f0f0f0f"
    hold = FakeHold()
    rig = make_ports(
        tags=(newer, older),
        images=(
            ModelWorkloadImage(image="runtime", tag=older),
            ModelWorkloadImage(image="delegation", tag=older),
        ),
        outside_overlay=frozenset({"delegation"}),
    )
    ports = LabRolloutPorts(
        registry=rig.ports.registry,
        workloads=rig.ports.workloads,
        applier=rig.ports.applier,
        check=rig.ports.check,
        status=rig.ports.status,
        hold=hold,
    )
    HandlerLabRolloutScheduled(ports=ports, settings=SETTINGS).handle(tick(T0))
    assert hold.roll is not None
    assert hold.roll.from_tag == older
    fresh = HandlerLabRolloutScheduled(ports=ports, settings=SETTINGS)
    event = fresh.handle(tick(T0 + timedelta(seconds=600)))
    assert event is not None
    assert event.outcome == "failed"
    assert len(rig.applier.applied) == 1


def test_the_hold_is_cleared_when_the_namespace_converges() -> None:
    newer = "20261215T0524Z-1a2b3c4d"
    older = "20261214T1906Z-0f0f0f0f"
    hold = FakeHold()
    hold.roll = ModelRoll(namespace="lab-dev", from_tag=older, to_tag=newer)
    rig = make_ports(
        tags=(newer, older),
        images=(ModelWorkloadImage(image="runtime", tag=newer),),
    )
    ports = LabRolloutPorts(
        registry=rig.ports.registry,
        workloads=rig.ports.workloads,
        applier=rig.ports.applier,
        check=rig.ports.check,
        status=rig.ports.status,
        hold=hold,
    )
    event = HandlerLabRolloutScheduled(ports=ports, settings=SETTINGS).handle(tick(T0))
    assert event is not None
    assert event.outcome == "completed"
    assert hold.roll is None
