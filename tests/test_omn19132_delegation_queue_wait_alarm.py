# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_lab_alarm's delegation queue-wait condition (OMN-19132).

A delegation receipt whose queue wait is large while its execution is short is a window in which no consumer
took the command. The receipts here are real files in a temporary runs directory, read by the adapter the
runtime backend uses. Queue-wait figures of the positive, negative and healthy controls are the measured ones;
the execution figures of the negative and healthy controls are synthetic.
"""

from __future__ import annotations

import inspect
import json
import os
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_lab_alarm.adapters.delegation_receipt_adapters import (
    FileDelegationReceiptSource,
)
from omnimarket.nodes.node_lab_alarm.adapters.inmemory_adapters import (
    InMemoryRunRecords,
)
from omnimarket.nodes.node_lab_alarm.handlers.alarm_route import (
    load_alarm_severity_table,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_delegation_queue_wait import (
    HandlerDelegationQueueWait,
    events_for,
    load_topics,
)
from omnimarket.nodes.node_lab_alarm.models.model_alarm_severity import (
    EnumAlarmSeverity,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_queue_wait import (
    EnumDelegationQueueWaitOutcome,
    ModelDelegationQueueWaitCommand,
    ModelDelegationQueueWaitResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    SCHEDULABLE_VERBS,
    ModelDelegationQueueWaitSettings,
    ModelLabAlarmOverlay,
)
from omnimarket.nodes.node_lab_alarm.runtime_lab_alarm_conditions import (
    CONDITION_VERBS,
    run_condition_verb,
)

pytestmark = pytest.mark.unit

_NOW = datetime(2026, 9, 21, 21, 10, tzinfo=UTC)
_POSITIVE = "60963977-b454-4f2d-adb0-b2e900d9cae5"
_NEGATIVE = "a5a5f1f1-2690-474e-bc1b-eef073a76763"
_HEALTHY_QUEUE_MS = (51, 54, 55, 63, 66, 76, 134, 544, 552)


def _write(
    runs: Path,
    run_id: str,
    queue_ms: int | None,
    exec_ms: int | None,
    *,
    age_s: float = 60,
    layout: tuple[str, ...] = ("receipt", "result", "terminal_payload", "payload"),
) -> Path:
    figures: dict[str, Any] = {}
    if queue_ms is not None:
        figures["queue_wait_ms"] = queue_ms
    if exec_ms is not None:
        figures["execution_duration_ms"] = exec_ms
    body: dict[str, Any] = figures
    for key in reversed(layout):
        body = {key: body}
    body["run_id"] = run_id
    path = runs / run_id / "receipt.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(body), encoding="utf-8")
    stamp = _NOW.timestamp() - age_s
    os.utime(path, (stamp, stamp))
    return path


def _settings(runs: Path) -> ModelDelegationQueueWaitSettings:
    return ModelDelegationQueueWaitSettings(
        runs_dir=str(runs),
        recent_window_seconds=900,
        queue_wait_above_ms=30000,
        execution_below_ms=10000,
    )


def _run(
    runs: Path, *, write: bool = True
) -> tuple[ModelDelegationQueueWaitResult, InMemoryRunRecords]:
    records = InMemoryRunRecords()
    handler = HandlerDelegationQueueWait(
        settings=_settings(runs),
        source=FileDelegationReceiptSource(str(runs)),
        records=records,
        clock=lambda: _NOW,
    )
    result = handler.handle(
        ModelDelegationQueueWaitCommand(correlation_id="c1", write=write)
    )
    return result, records


def test_positive_control_raises_exactly_one_alarm(tmp_path: Path) -> None:
    path = _write(tmp_path, _POSITIVE, 244799, 9728)
    _write(tmp_path, _NEGATIVE, 134, 9000)
    result, _ = _run(tmp_path)
    assert result.outcome is EnumDelegationQueueWaitOutcome.ALARM
    assert len(result.alarms) == 1
    (alarm,) = result.alarms
    # AC5: the fact it read, by path, run id and both figures.
    assert alarm.startswith(f"run:{_POSITIVE}: ")
    assert "queue_wait_ms=244799" in alarm
    assert "execution_duration_ms=9728" in alarm
    assert f"receipt={path}" in alarm


def test_negative_and_healthy_controls_raise_nothing(tmp_path: Path) -> None:
    _write(tmp_path, _NEGATIVE, 134, 9000)
    for index, queue_ms in enumerate(_HEALTHY_QUEUE_MS):
        _write(tmp_path, f"healthy-{index}", queue_ms, 2000)
    result, _ = _run(tmp_path)
    assert result.outcome is EnumDelegationQueueWaitOutcome.OK
    assert result.alarms == ()
    assert result.evaluated == len(_HEALTHY_QUEUE_MS) + 1


def test_slow_inference_with_a_long_wait_raises_nothing(tmp_path: Path) -> None:
    _write(tmp_path, "slow", 244799, 115561)
    _write(tmp_path, "slow-at-ceiling", 244799, 10000)
    result, _ = _run(tmp_path)
    assert result.outcome is EnumDelegationQueueWaitOutcome.OK
    assert result.alarms == ()
    assert result.evaluated == 2


@pytest.mark.parametrize(
    "layout",
    [
        ("receipt", "result", "terminal_payload", "payload"),
        ("receipt", "result", "terminal_payload"),
        ("receipt", "result", "handler_result"),
        ("receipt", "result"),
    ],
)
def test_every_receipt_layout_is_read(tmp_path: Path, layout: tuple[str, ...]) -> None:
    _write(tmp_path, _POSITIVE, 244799, 9728, layout=layout)
    result, _ = _run(tmp_path)
    assert len(result.alarms) == 1


def test_no_recent_receipts_is_recorded_as_no_evidence(tmp_path: Path) -> None:
    _write(tmp_path, _POSITIVE, 244799, 9728, age_s=901)
    result, records = _run(tmp_path)
    assert result.outcome is EnumDelegationQueueWaitOutcome.NO_EVIDENCE
    assert result.evaluated == 0
    (record,) = records.records
    (report,) = record["reports"]
    assert report["condition"] == "delegation_queue_wait"
    assert report["outcome"] == "NO_EVIDENCE"
    assert "evaluated=0" in report["evidence"]

    cleared = tmp_path / "cleared"
    _write(cleared, _NEGATIVE, 134, 9000)
    _, other = _run(cleared)
    assert other.records[0]["reports"][0]["outcome"] == "OK"
    assert "evaluated=1" in other.records[0]["reports"][0]["evidence"]


def test_receipts_without_both_figures_are_no_evidence(tmp_path: Path) -> None:
    _write(tmp_path, "unstamped", None, 9000)
    result, _ = _run(tmp_path)
    assert result.outcome is EnumDelegationQueueWaitOutcome.NO_EVIDENCE
    assert result.unmeasured == 1


def test_missing_runs_dir_is_indeterminate(tmp_path: Path) -> None:
    result, _ = _run(tmp_path / "absent")
    assert result.outcome is EnumDelegationQueueWaitOutcome.INDETERMINATE


def test_only_unreadable_receipts_is_indeterminate(tmp_path: Path) -> None:
    path = _write(tmp_path, "broken", 1, 1)
    path.write_text("{not json", encoding="utf-8")
    os.utime(path, (_NOW.timestamp(), _NOW.timestamp()))
    result, _ = _run(tmp_path)
    assert result.outcome is EnumDelegationQueueWaitOutcome.INDETERMINATE
    assert result.unreadable == 1


def test_probe_records_nothing_and_events_name_the_outcome(tmp_path: Path) -> None:
    _write(tmp_path, _POSITIVE, 244799, 9728)
    result, records = _run(tmp_path, write=False)
    assert records.records == []
    topics = load_topics()
    chain = events_for(result, topics)
    assert [topic for topic, _ in chain] == [
        topics["delegation_queue_wait_run_started"],
        topics["delegation_queue_wait_run_failed"],
    ]


def test_cli_verb_prints_the_alarm(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    example = (
        resources.files("omnimarket.nodes.node_lab_alarm") / "overlay.example.yaml"
    )
    raw = yaml.safe_load(example.read_text(encoding="utf-8"))
    raw["bus"]["backend"] = "runtime"
    raw.pop("alarm_delivery", None)
    raw.pop("verdict_record", None)
    raw["delegation_queue_wait"]["runs_dir"] = str(tmp_path)
    path = _write(tmp_path, _POSITIVE, 244799, 9728)
    now = datetime.now(UTC).timestamp()
    os.utime(path, (now, now))
    code = run_condition_verb(
        "delegation-queue-wait-probe",
        "none",
        overlay=ModelLabAlarmOverlay.model_validate(raw),
    )
    printed = capsys.readouterr().out
    assert code == 2
    assert printed.count("\nALARM ") == 1
    assert f"run:{_POSITIVE}" in printed
    assert {"delegation-queue-wait", "delegation-queue-wait-probe"} <= set(
        CONDITION_VERBS
    )
    assert "delegation-queue-wait" in SCHEDULABLE_VERBS


def test_no_send_is_wired() -> None:
    assert "delivery" not in inspect.signature(HandlerDelegationQueueWait).parameters
    source = load_alarm_severity_table().source("delegation_queue_wait")
    assert source.severity is EnumAlarmSeverity.DROP
