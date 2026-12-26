# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A failed or rolled-back scheduled lab roll raises one alarm through the alert channel (OMN-27589, AC10)."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.models.lab_rollout.model_lab_rollout_decision import ModelWorkloadImage
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_alert_channel import (
    AlertChannelSender,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    FileFailedRollAlarm,
    LabRolloutCommandError,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_failed_roll_alarm import (
    HandlerFailedRollAlarm,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_lab_rollout_scheduled import (
    HandlerLabRolloutScheduled,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.runtime_lab_rollout_tick import (
    run_once,
)
from tests.nodes.node_lab_rollout_scheduled_effect.test_golden_chain_lab_rollout_scheduled import (
    SETTINGS,
    T0,
    Rig,
    make_ports,
    tick,
)

pytestmark = pytest.mark.unit

OLD = "20261214T1906Z-0f0f0f0f"
NEW = "20261219T121025Z-f98a6b54"
NEWEST = "20261219T123004Z-8abed81e"


class Channel:
    def __init__(self, problem: str = "") -> None:
        self.sent: list[str] = []
        self.problem = problem

    def __call__(self, text: str) -> str:
        if not self.problem:
            self.sent.append(text)
        return self.problem


def _rig(
    state_dir: Path,
    channel: Channel,
    *,
    tags: tuple[str, ...] = (NEW, OLD),
    apply_raises: Exception | None = None,
) -> Rig:
    rig = make_ports(
        tags=tags,
        images=(ModelWorkloadImage(image="runtime", tag=OLD),),
        apply_raises=apply_raises,
    )
    alarm = HandlerFailedRollAlarm(
        state=FileFailedRollAlarm(state_dir / "failed-roll-alarm.json"),
        send=channel,
        status=rig.status,
        gate_state_file=state_dir / "alarm-post-gate.json",
    )
    return replace(rig, ports=replace(rig.ports, alarm=alarm))


def _run(rig: Rig, at: datetime) -> str:
    event = HandlerLabRolloutScheduled(
        ports=rig.ports, settings=SETTINGS, clock=lambda: at
    ).handle(tick(at))
    assert event is not None
    return event.detail


def _refused(cause: str = "error: the Job is invalid") -> LabRolloutCommandError:
    return LabRolloutCommandError(f"kubectl exited 1: {cause}")


def test_failed_roll_alarms_once_naming_namespace_tags_and_cause(
    tmp_path: Path,
) -> None:
    channel = Channel()
    _run(_rig(tmp_path, channel, apply_raises=_refused()), T0)
    assert len(channel.sent) == 1
    text = channel.sent[0]
    assert "lab-dev" in text
    assert f"{NEW} did not roll" in text
    assert f"still running {OLD}" in text
    assert "error: the Job is invalid" in text


def test_failed_roll_alarms_same_cause_once_across_restarts_and_newer_tags(
    tmp_path: Path,
) -> None:
    channel = Channel()
    _run(_rig(tmp_path, channel, apply_raises=_refused()), T0)
    for n, tags in enumerate(((NEW, OLD), (NEWEST, NEW, OLD)), start=1):
        _run(
            _rig(tmp_path, channel, tags=tags, apply_raises=_refused()),
            T0 + timedelta(minutes=10 * n),
        )
    assert len(channel.sent) == 1


def test_failed_roll_alarms_a_different_cause_is_raised(tmp_path: Path) -> None:
    channel = Channel()
    _run(_rig(tmp_path, channel, apply_raises=_refused()), T0)
    other = _rig(tmp_path, channel, apply_raises=_refused("error: forbidden"))
    _run(other, T0 + timedelta(minutes=10))
    again = _rig(tmp_path, channel, apply_raises=_refused())
    _run(again, T0 + timedelta(minutes=20))
    assert len(channel.sent) == 2


def test_failed_roll_alarms_resolve_with_one_row_on_the_next_rolled_run(
    tmp_path: Path,
) -> None:
    channel = Channel()
    _run(_rig(tmp_path, channel, apply_raises=_refused()), T0)
    good = _rig(tmp_path, channel)
    _run(good, T0 + timedelta(minutes=10))
    assert [r.verdict.value for r in good.status.rows] == ["rolled", "alarm_resolved"]
    later = _rig(tmp_path, channel)
    _run(later, T0 + timedelta(minutes=20))
    assert "alarm_resolved" not in [r.verdict.value for r in later.status.rows]
    _run(_rig(tmp_path, channel, apply_raises=_refused()), T0 + timedelta(minutes=30))
    assert [("did not roll" in text) for text in channel.sent] == [True, False, True]
    assert "Lab rollout recovered in namespace lab-dev" in channel.sent[1]


def test_failed_roll_alarms_a_rolled_run_with_nothing_raised_writes_no_row(
    tmp_path: Path,
) -> None:
    channel = Channel()
    good = _rig(tmp_path, channel)
    _run(good, T0)
    assert [r.verdict.value for r in good.status.rows] == ["rolled"]
    assert channel.sent == []


def test_failed_roll_alarms_unsent_alarm_fails_the_run_and_is_retried(
    tmp_path: Path,
) -> None:
    broken = Channel("SLACK_BOT_TOKEN/SLACK_CHANNEL_ID could not be read")
    detail = _run(_rig(tmp_path, broken, apply_raises=_refused()), T0)
    assert "SLACK_CHANNEL_ID could not be read" in detail
    working = Channel()
    # A held or idle run writes no row; the unsent alarm still goes out.
    idle = _rig(tmp_path, working, tags=(OLD,))
    _run(idle, T0 + timedelta(minutes=10))
    assert len(working.sent) == 1
    assert f"{NEW} did not roll" in working.sent[0]


def _lib(tmp_path: Path, body: str) -> dict[str, str]:
    lib = tmp_path / "alert-channel.sh"
    lib.write_text(body, encoding="utf-8")
    return {"ONEX_ALERT_CHANNEL_LIB": str(lib), "PATH": "/usr/bin:/bin"}


def _sender(env: dict[str, str], tmp_path: Path) -> AlertChannelSender:
    return AlertChannelSender(
        env,
        registry_root=None,
        log=tmp_path / "f.log",
        library="alert-channel.sh",
        timeout_s=30,
    )


def test_failed_roll_alarms_sender_calls_the_shared_alarm_function(
    tmp_path: Path,
) -> None:
    out = tmp_path / "sent.txt"
    env = _lib(
        tmp_path, f'alert_channel_alarm() {{ printf "%s|%s" "$1" "$2" > {out}; }}\n'
    )
    assert _sender(env, tmp_path)("hi") == ""
    assert out.read_text(encoding="utf-8") == "lab_rollout|hi"


def test_failed_roll_alarms_sender_names_the_unreadable_keys(tmp_path: Path) -> None:
    env = _lib(
        tmp_path,
        'alert_channel_alarm() { echo "ALARM NOT DELIVERED:'
        ' SLACK_BOT_TOKEN/SLACK_CHANNEL_ID unresolved" >> "$ONEX_ALERT_DELIVERY_LOG";'
        " return 1; }\n",
    )
    problem = _sender(env, tmp_path)("hi")
    assert "SLACK_BOT_TOKEN/SLACK_CHANNEL_ID could not be read" in problem


def test_failed_roll_alarms_sender_names_the_library_key_when_absent(
    tmp_path: Path,
) -> None:
    problem = _sender({}, tmp_path)("hi")
    assert "ONEX_ALERT_CHANNEL_LIB" in problem
    assert "OMNI_HOME" in problem


def test_failed_roll_alarms_from_the_host_tick_keeps_state_beside_the_hold(
    tmp_path: Path,
) -> None:
    out = tmp_path / "sent.txt"
    env = _lib(tmp_path, f'alert_channel_alarm() {{ printf "%s" "$2" >> {out}; }}\n')
    env["LAB_ROLLOUT_NAMESPACE"] = "lab-dev"
    state_dir = tmp_path / "state"
    for n in range(2):
        run_once(
            environ=env,
            now=T0 + timedelta(hours=n),
            state_dir=state_dir,
            command_timeout_s=30,
        )
    assert out.read_text(encoding="utf-8").count("in namespace lab-dev") == 1
    assert (state_dir / "failed-roll-alarm.json").is_file()
