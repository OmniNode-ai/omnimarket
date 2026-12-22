# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for the onex_dev_image_stale condition handler.

Golden: with the handler wired to an in-memory source and streak store, a running tag older than
the newest registry tag past the tag-lag bound alarms under subject ``newer-tag``; an unbuilt merge
past the merge-lag bound alarms under ``unbuilt-merge``. Error: an unreadable or empty registry
yields INDETERMINATE, never OK and never ALARM. Failing control: zero-replica workloads are skipped
entirely; all-zero replicas is INDETERMINATE. Seam: streak persistence with persist_runs=2 waits
on run 1 and alarms on run 2.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pydantic
import pytest
import yaml

from omnimarket.models.lab_alarm_delivery import ModelLabAlarm
from omnimarket.nodes.node_lab_alarm.adapters import runtime_adapters
from omnimarket.nodes.node_lab_alarm.adapters.inmemory_adapters import (
    InMemoryDevImageSource,
    InMemoryGrowthStreaks,
)
from omnimarket.nodes.node_lab_alarm.adapters.runtime_adapters import SshDevImageSource
from omnimarket.nodes.node_lab_alarm.handlers.handler_onex_dev_image_stale import (
    CONDITION,
    HandlerOnexDevImageStale,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_onex_dev_image_stale import (
    EnumOnexDevImageStaleOutcome,
    ModelDevImageReadings,
    ModelOnexDevImageStaleCommand,
    ModelOnexDevImageStaleResult,
    ModelRunningWorkload,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    ModelConditionPersistence,
    ModelLabAlarmOverlay,
    ModelOnexDevImageStaleSettings,
)
from omnimarket.nodes.node_lab_alarm.protocols import DevImageSourceUnreadableError

pytestmark = pytest.mark.unit

_CLOCK = datetime(2026, 12, 15, 22, 0, 0, tzinfo=UTC)
_TAG_OLD = "20261214T1906Z-4086189d"
_TAG_NEW = "20261215T2200Z-bbbbbbbb"
_TAGS = ("20261214T1221Z-aaaaaaaa", _TAG_OLD, _TAG_NEW)
_TAG_NEW_DT = datetime(2026, 12, 15, 22, 0, 0, tzinfo=UTC)


def _settings(
    *,
    tag_lag: float = 3600.0,
    merge_lag: float = 3600.0,
    persist_runs: int = 1,
) -> ModelOnexDevImageStaleSettings:
    return ModelOnexDevImageStaleSettings(
        host_command=("ssh", "example-host"),
        namespace="example-ns",
        workload_selector="app=example",
        registry_tags_url="http://registry.example/v2/runtime/tags/list",
        clone_path="/srv/example",
        branch="origin/dev",
        timeout_seconds=10,
        tag_lag_bound_seconds=tag_lag,
        merge_lag_bound_seconds=merge_lag,
        persistence=ModelConditionPersistence(
            persist_runs=persist_runs,
            streak_path=".onex_state/lab-alarm/dev-image-stale.json",
        ),
    )


def _command() -> ModelOnexDevImageStaleCommand:
    return ModelOnexDevImageStaleCommand(correlation_id="stale-1", write=True)


def _workloads(
    tag: str, replicas: int = 1, count: int = 1
) -> tuple[ModelRunningWorkload, ...]:
    return tuple(
        ModelRunningWorkload(
            name=f"svc-{i}", tag=tag, image_id=f"sha-{i}", replicas=replicas
        )
        for i in range(count)
    )


def _readings(
    *,
    workloads: tuple[ModelRunningWorkload, ...] = (),
    registry_tags: tuple[str, ...] = _TAGS,
    newest_merge_at: datetime | None = None,
) -> ModelDevImageReadings:
    return ModelDevImageReadings(
        workloads=workloads,
        registry_tags=registry_tags,
        newest_merge_at=newest_merge_at or _TAG_NEW_DT,
    )


class _Rig:
    """One handler over in-memory fixtures: a dev-image source, a streak store, a clock."""

    def __init__(
        self,
        *,
        readings: ModelDevImageReadings | None = None,
        unreadable: str | None = None,
        settings: ModelOnexDevImageStaleSettings | None = None,
        clock: datetime = _CLOCK,
    ) -> None:
        self._clock = clock
        self.source = InMemoryDevImageSource(readings=readings, unreadable=unreadable)
        self.streaks = InMemoryGrowthStreaks()
        self.handler = HandlerOnexDevImageStale(
            settings=settings or _settings(),
            source=self.source,
            streaks=self.streaks,
            delivery=None,
            clock=lambda: self._clock,
        )

    def run(self) -> ModelOnexDevImageStaleResult:
        return self.handler.handle(_command())


def test_replay_of_2026_12_15_evidence_alarms_at_first_poll_past_bound() -> None:
    """17 workloads on old tag, newest registry tag 3601s ago -> ALARM newer-tag; 3599s -> OK."""
    readings = _readings(
        workloads=_workloads(_TAG_OLD, replicas=1, count=17),
        registry_tags=_TAGS,
    )
    alarm_clock = _TAG_NEW_DT + timedelta(seconds=3601)
    ok_clock = _TAG_NEW_DT + timedelta(seconds=3599)

    rig_alarm = _Rig(readings=readings, clock=alarm_clock)
    result = rig_alarm.run()
    assert result.outcome == EnumOnexDevImageStaleOutcome.ALARM
    assert any("dev-image-stale:newer-tag:" in a for a in result.alarms)

    rig_ok = _Rig(readings=readings, clock=ok_clock)
    result_ok = rig_ok.run()
    assert result_ok.outcome == EnumOnexDevImageStaleOutcome.OK
    assert result_ok.alarms == ()


def test_newest_tag_running_is_ok() -> None:
    """All workloads on newest tag, merge older -> OK, no alarms."""
    merge = _TAG_NEW_DT - timedelta(seconds=7200)
    readings = _readings(
        workloads=_workloads(_TAG_NEW, replicas=1, count=3),
        registry_tags=_TAGS,
        newest_merge_at=merge,
    )
    result = _Rig(readings=readings).run()
    assert result.outcome == EnumOnexDevImageStaleOutcome.OK
    assert result.alarms == ()


def test_unreadable_registry_is_indeterminate() -> None:
    """Source raises DevImageSourceUnreadableError -> INDETERMINATE, never OK or ALARM."""
    rig = _Rig(unreadable="registry")
    result = rig.run()
    assert result.outcome == EnumOnexDevImageStaleOutcome.INDETERMINATE
    assert result.failure.startswith("indeterminate:")


def test_empty_registry_is_indeterminate() -> None:
    """Empty registry_tags -> INDETERMINATE."""
    readings = _readings(
        workloads=_workloads(_TAG_OLD),
        registry_tags=(),
    )
    result = _Rig(readings=readings).run()
    assert result.outcome == EnumOnexDevImageStaleOutcome.INDETERMINATE
    assert result.failure.startswith("indeterminate:")


def test_zero_replica_workloads_are_skipped() -> None:
    """One workload replicas=0 on old tag + one replicas=1 on newest -> OK; all zero -> INDETERMINATE."""
    mixed = (
        ModelRunningWorkload(
            name="old-svc", tag=_TAG_OLD, image_id="sha-old", replicas=0
        ),
        ModelRunningWorkload(
            name="new-svc", tag=_TAG_NEW, image_id="sha-new", replicas=1
        ),
    )
    readings_mixed = _readings(workloads=mixed, registry_tags=_TAGS)
    result_mixed = _Rig(readings=readings_mixed).run()
    assert result_mixed.outcome == EnumOnexDevImageStaleOutcome.OK
    assert result_mixed.alarms == ()

    all_zero = (
        ModelRunningWorkload(name="a", tag=_TAG_OLD, image_id="sha-a", replicas=0),
        ModelRunningWorkload(name="b", tag=_TAG_NEW, image_id="sha-b", replicas=0),
    )
    readings_zero = _readings(workloads=all_zero, registry_tags=_TAGS)
    result_zero = _Rig(readings=readings_zero).run()
    assert result_zero.outcome == EnumOnexDevImageStaleOutcome.INDETERMINATE
    assert result_zero.failure.startswith("indeterminate:")


def test_unbuilt_merge_past_bound_alarms() -> None:
    """A merge newer than the newest tag, 4200s old with a 3600s bound -> ALARM unbuilt-merge; 100s old -> OK."""
    clock = _TAG_NEW_DT + timedelta(seconds=7200)
    merged = _TAG_NEW_DT + timedelta(seconds=3000)
    readings_alarm = _readings(workloads=_workloads(_TAG_NEW), newest_merge_at=merged)
    result_alarm = _Rig(readings=readings_alarm, clock=clock).run()
    assert result_alarm.outcome == EnumOnexDevImageStaleOutcome.ALARM
    assert any("dev-image-stale:unbuilt-merge:" in a for a in result_alarm.alarms)

    readings_ok = _readings(
        workloads=_workloads(_TAG_NEW),
        newest_merge_at=clock - timedelta(seconds=100),
    )
    result_ok = _Rig(readings=readings_ok, clock=clock).run()
    assert result_ok.outcome == EnumOnexDevImageStaleOutcome.OK
    assert result_ok.alarms == ()


def test_streak_waits_then_alarms() -> None:
    """persist_runs=2: run 1 is OK with reason 'waiting:', run 2 ALARMs."""
    readings = _readings(
        workloads=_workloads(_TAG_OLD, replicas=1, count=17),
        registry_tags=_TAGS,
    )
    alarm_clock = _TAG_NEW_DT + timedelta(seconds=3601)
    settings = _settings(persist_runs=2)

    rig = _Rig(readings=readings, settings=settings, clock=alarm_clock)
    result1 = rig.run()
    assert result1.outcome == EnumOnexDevImageStaleOutcome.OK
    assert any("waiting:" in r for r in result1.reasons)

    result2 = rig.run()
    assert result2.outcome == EnumOnexDevImageStaleOutcome.ALARM
    assert any("dev-image-stale:newer-tag:" in a for a in result2.alarms)


def test_condition_name() -> None:
    assert CONDITION == "onex_dev_image_stale"


def test_alarm_line_splits_into_a_valid_lab_alarm() -> None:
    """The delivery splits each alarm line at the first ': ' into subject and detail."""
    readings = _readings(workloads=_workloads(_TAG_OLD), registry_tags=_TAGS)
    result = _Rig(readings=readings, clock=_TAG_NEW_DT + timedelta(seconds=3601)).run()
    subject, separator, detail = result.alarms[0].partition(": ")
    assert separator
    alarm = ModelLabAlarm(condition=CONDITION, subject=subject, detail=detail)
    assert alarm.subject == "dev-image-stale:newer-tag"


def test_a_probe_keeps_no_streak() -> None:
    readings = _readings(workloads=_workloads(_TAG_OLD), registry_tags=_TAGS)
    rig = _Rig(readings=readings, clock=_TAG_NEW_DT + timedelta(seconds=3601))
    rig.handler.handle(ModelOnexDevImageStaleCommand(correlation_id="p", write=False))
    assert rig.streaks.streaks == {}


_NODE = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes/node_lab_alarm"


def test_the_example_overlay_loads_and_the_bounds_have_no_default() -> None:
    raw = yaml.safe_load((_NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
    overlay = ModelLabAlarmOverlay.model_validate(raw)
    assert overlay.onex_dev_image_stale is not None
    for key in ("tag_lag_bound_seconds", "merge_lag_bound_seconds"):
        broken = json.loads(json.dumps(raw))
        del broken["onex_dev_image_stale"][key]
        with pytest.raises(pydantic.ValidationError):
            ModelLabAlarmOverlay.model_validate(broken)


def _deployments(replicas: int) -> str:
    return json.dumps(
        {
            "items": [
                {
                    "metadata": {"name": "rt-a"},
                    "spec": {
                        "replicas": replicas,
                        "template": {
                            "spec": {
                                "containers": [{"image": f"reg.example/rt:{_TAG_OLD}"}]
                            }
                        },
                    },
                }
            ]
        }
    )


_PODS = json.dumps(
    {
        "items": [
            {
                "metadata": {"name": "rt-a-abc12"},
                "status": {
                    "containerStatuses": [{"imageID": "reg.example/rt@sha256:1"}]
                },
            }
        ]
    }
)


def _fake_run(
    monkeypatch: pytest.MonkeyPatch,
    answers: dict[str, tuple[int, str]],
    seen: list[Sequence[str]],
) -> None:
    def _run(argv: Sequence[str], **_: object) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        joined = " ".join(argv)
        for key, (code, out) in answers.items():
            if key in joined:
                return subprocess.CompletedProcess(
                    argv, code, stdout=out, stderr="boom"
                )
        raise AssertionError(f"unexpected command {joined}")

    monkeypatch.setattr(runtime_adapters.subprocess, "run", _run)


def _source() -> SshDevImageSource:
    return SshDevImageSource(
        ("ssh", "example-host"),
        "example-ns",
        "app=example",
        "http://registry.example/tags",
        "/srv/example",
        "origin/dev",
        5.0,
    )


def test_the_source_reads_the_three_things_through_the_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[Sequence[str]] = []
    _fake_run(
        monkeypatch,
        {
            "deployments": (0, _deployments(2)),
            "pods": (0, _PODS),
            "registry.example": (0, json.dumps({"tags": list(_TAGS)})),
            "log": (0, "2026-12-14T19:00:00+00:00\n"),
        },
        seen,
    )
    readings = _source().read()
    assert readings.workloads[0].tag == _TAG_OLD
    assert readings.workloads[0].replicas == 2
    assert readings.workloads[0].image_id == "reg.example/rt@sha256:1"
    assert readings.registry_tags == _TAGS
    assert readings.newest_merge_at == datetime(2026, 12, 14, 19, 0, tzinfo=UTC)
    assert all(argv[:2] == ["ssh", "example-host"] for argv in seen)
    assert len(seen) == 4


@pytest.mark.parametrize(
    ("answers", "source"),
    [
        ({"registry.example": (22, "")}, "registry"),
        ({"registry.example": (0, json.dumps({"tags": []}))}, "registry"),
        ({"registry.example": (0, "not json")}, "registry"),
        ({"log": (0, "\n")}, "merge"),
        ({"deployments": (0, json.dumps({"items": []}))}, "workloads"),
    ],
)
def test_an_unreadable_or_empty_read_names_its_source(
    monkeypatch: pytest.MonkeyPatch,
    answers: dict[str, tuple[int, str]],
    source: str,
) -> None:
    base = {
        "deployments": (0, _deployments(1)),
        "pods": (0, _PODS),
        "registry.example": (0, json.dumps({"tags": list(_TAGS)})),
        "log": (0, "2026-12-14T19:00:00+00:00\n"),
    }
    _fake_run(monkeypatch, {**base, **answers}, [])
    with pytest.raises(DevImageSourceUnreadableError) as raised:
        _source().read()
    assert raised.value.source == source
