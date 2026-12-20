# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The alarm tick reads its hook events and its alert channel without a container or an env file (OMN-27826).

The lab unit exited 3 on every tick: hook events were read by shelling into a database container the lab no longer
runs, and the alert sender exited 2 because ``alert_channel_send`` treats a credential that is not in its environment
as "not configured". The tick now reads hook events through a read-only projection reader and delivers alarms through
``alert_channel_alarm`` (which resolves its credentials from the settings store) where the library has it.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.handlers.handler_silent_failure_alarm import (
    HandlerSilentFailureAlarm,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.handlers.hook_events_reader import (
    HookEventsUnreadableError,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.models import (
    ModelSilentFailureAlarmRequest,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.protocols import (
    ProtocolHookEventsReader,
)
from tests.nodes.node_silent_failure_alarm_compute.test_golden_chain_silent_failure_alarm_compute import (
    HOST_NOW,
    RECORDED,
    Watch,
    world,
)

pytestmark = pytest.mark.unit


class _Reader:
    """A reader that answers every host with an event a minute old."""

    def read(self, since: datetime) -> Mapping[str, datetime]:
        return {host: HOST_NOW - timedelta(minutes=1) for host in RECORDED}


class _Unreadable:
    def read(self, since: datetime) -> Mapping[str, datetime]:
        raise HookEventsUnreadableError(
            "claude_hook_events projection unreadable: OMNINODE_INTERNAL_DB_URL is unset"
        )


def _tick(
    tmp_path: Path,
    reader: ProtocolHookEventsReader,
    *,
    command: tuple[str, ...] | None = None,
):
    options = world(tmp_path)
    if command is not None:
        options = options.model_copy(update={"hook_events_command": command})
    from omnimarket.models.silent_failure_alarm import ModelDrainerObservation

    watches = {
        host: Watch(
            ModelDrainerObservation(job_state="not-running", status_readable=False)
        )
        for host in RECORDED
    }
    handler = HandlerSilentFailureAlarm(options, host_watches=watches)
    handler.use_hook_events_reader(reader)
    return handler.handle(ModelSilentFailureAlarmRequest(now=HOST_NOW))


def test_reader_read_means_exit_zero(tmp_path: Path) -> None:
    result = _tick(tmp_path, _Reader())
    assert result.exit_code == 0, result.warnings
    assert "hook_events=projection" in result.summary
    assert not [w for w in result.warnings if "hook events" in w]


def test_unreadable_reader_exits_three_naming_the_source(tmp_path: Path) -> None:
    result = _tick(tmp_path, _Unreadable())
    assert result.exit_code == 3
    assert "hook_events=projection" in result.summary
    assert any(
        "hook events could not be read" in w and "claude_hook_events" in w
        for w in result.warnings
    ), result.warnings


def test_reader_replaces_the_command(tmp_path: Path) -> None:
    result = _tick(tmp_path, _Reader(), command=("/nonexistent-hook-events-command",))
    assert result.exit_code == 0, result.warnings
    assert not [w for w in result.warnings if "nonexistent" in w]


def test_installer_contract_reads_hook_events_without_a_container() -> None:
    unit = load_units()["silent-failure-alarm"]
    assert "docker" not in json.dumps(unit)
    document = unit["config_file"]["document"]
    assert document["hook_events_source"] == "projection"
    assert "host" not in document["drainer"]
    assert "hook_events_command" not in document
    assert "OMNINODE_INTERNAL_DB_URL" in unit["systemd"]["store_environment"]["names"]


def _deliver(tmp_path: Path, library: str) -> tuple[bool, str, str | None, str]:
    options = world(tmp_path)
    lib = tmp_path / "lib.sh"
    sent = tmp_path / "sent.txt"
    lib.write_text(library.replace("SENT", str(sent)))
    handler = HandlerSilentFailureAlarm(options.model_copy(update={"alert_lib": lib}))
    delivered, detail, ref = handler._deliver("cat", "the text")
    return delivered, detail, ref, sent.read_text() if sent.exists() else ""


def test_alarm_sender_used_when_the_library_has_it(tmp_path: Path) -> None:
    delivered, _, _, sent = _deliver(
        tmp_path,
        "alert_channel_send() { return 2; }\n"
        'alert_channel_alarm() { printf "%s\\n" "$2" >> SENT; echo 1234567890.123; }\n',
    )
    assert delivered
    assert sent == "the text\n"


def test_send_only_library_still_delivers(tmp_path: Path) -> None:
    delivered, _, _, sent = _deliver(
        tmp_path,
        'alert_channel_send() { printf "%s\\n" "$2" >> SENT; echo 1234567890.123; }\n',
    )
    assert delivered
    assert sent == "the text\n"
