# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One alarm host with a recorded alert channel, for the OMN-26619 alarm tests."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from omnimarket.nodes.node_silent_failure_alarm_effect.handlers.handler_silent_failure_alarm import (
    HandlerSilentFailureAlarm,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.models import (
    ModelSilentFailureAlarmOptions,
    ModelSilentFailureAlarmRequest,
    ModelSilentFailureAlarmResult,
)
from tests.helpers.fake_alarm_ledger import LEDGER_FIXTURE_NAME
from tests.nodes.node_silent_failure_alarm_compute.test_golden_chain_silent_failure_alarm_compute import (
    HOST_NOW,
    world,
)


class AlarmHost:
    """A host that reads every other condition healthy, so only the one under test can post."""

    def __init__(self, tmp_path: Path, **declared: object) -> None:
        self.channel = tmp_path / "channel.txt"
        options: ModelSilentFailureAlarmOptions = world(tmp_path)
        lib = tmp_path / "recording-alert.sh"
        lib.write_text(
            'alert_channel_alarm() { printf "%s\\n" "$2" >> "'
            + str(self.channel)
            + '"; echo 1234567890.123; }\n'
        )
        self.options = options.model_copy(
            update={
                "alert_lib": lib,
                "host_id": "host-one",
                "host_aliases": {},
                "hook_events_command": None,
                "dispatch_command": ("true",),
                **declared,
            }
        )
        self.ledger = self.options.registry_root / LEDGER_FIXTURE_NAME
        self.minute = 0

    def seed(self, row: str) -> None:
        with self.ledger.open("a", encoding="utf-8") as handle:
            handle.write(row + "\n")

    def tick(self) -> ModelSilentFailureAlarmResult:
        self.minute += 5
        return HandlerSilentFailureAlarm(self.options).handle(
            ModelSilentFailureAlarmRequest(
                now=HOST_NOW + timedelta(minutes=self.minute)
            )
        )

    def stamp(self) -> str:
        at = HOST_NOW + timedelta(minutes=self.minute)
        return at.strftime("%Y-%m-%dT%H:%M:%SZ")

    def posts(self, containing: str) -> list[str]:
        if not self.channel.exists():
            return []
        lines = self.channel.read_text(encoding="utf-8").splitlines()
        return [line for line in lines if containing in line]
