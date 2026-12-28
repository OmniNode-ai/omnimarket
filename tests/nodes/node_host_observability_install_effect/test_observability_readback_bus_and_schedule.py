# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The readback on the bus and on a schedule (OMN-26657, AC1 and AC3): one event per run, a timer that runs it."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryOutcome,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.nodes.node_host_observability_install_effect.handlers.handler_observability_install import (
    HandlerObservabilityInstall,
)
from omnimarket.nodes.node_host_observability_install_effect.handlers.publish_readback import (
    readback_publish_default,
    readback_topic,
)
from omnimarket.nodes.node_host_observability_install_effect.handlers.schedule import (
    ReadbackScheduler,
    load_schedule,
)
from omnimarket.nodes.node_host_observability_install_effect.models.model_observability import (
    ModelObservabilityInstallRequest,
)
from tests.nodes.node_host_observability_install_effect.test_observability_install import (
    _document,
    _table,
    _write_overlay,
)

NOW = datetime(2026, 12, 10, 22, 0, 0, tzinfo=UTC)


class _Publisher:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, bytes]] = []

    def publish(self, topic: str, key: str, payload: bytes) -> None:
        self.sent.append((topic, key, payload))


def _get(failed: dict[str, float]) -> Any:
    def get(url: str) -> str:
        if "node_systemd_unit_state" in url or "node_systemd_unit_state" in _decoded(
            url
        ):
            data = failed
        elif "last_over_time" in _decoded(url):
            data = {"host-a": 4.0, "host-b": 300.0}
        else:
            data = {"host-a": 1.0, "host-b": 1.0}
        return json.dumps(
            {
                "status": "success",
                "data": {
                    "result": [
                        {"metric": {"host": h}, "value": [0, str(v)]}
                        for h, v in data.items()
                    ]
                },
            }
        )

    return get


def _decoded(url: str) -> str:
    import urllib.parse

    return urllib.parse.unquote_plus(url)


def _run(tmp_path: Path, *, publish_section: bool, publish: bool = True):
    document = _document(tmp_path)
    if publish_section:
        document["publish"] = {"bus": "inmemory", "bus_lane": "dev", "timeout_s": 5}
    else:
        document.pop("publish", None)
    overlay_file = _write_overlay(tmp_path, document)
    publisher = _Publisher()
    handler = HandlerObservabilityInstall(
        hosts=lambda _file: _table(["host-a", "host-b"]),
        get=_get({"host-b": 2.0}),
        environ={},
        publisher=publisher,
        clock=lambda: NOW,
        # The stall alarm of a publishing readback has its own tests (test_io_stall_alarm.py).
        deliver=lambda request: ModelLabAlarmDeliveryResult(
            correlation_id=request.correlation_id,
            condition=request.condition,
            outcome=EnumDeliveryOutcome.NOTHING_NEW,
            deliveries=(),
            cleared=(),
            retried=(),
            state_kept=False,
        ),
    )
    result = handler.handle(
        ModelObservabilityInstallRequest(
            host_name="host-a",
            mode="readback",
            overlay_file=overlay_file,
            publish=publish,
        )
    )
    return result, publisher


def test_readback_publishes_one_event_with_every_state_age_and_failed_service(
    tmp_path: Path,
) -> None:
    result, publisher = _run(tmp_path, publish_section=True)
    assert result.exit_code == 1
    assert f"PUBLISHED {readback_topic()}" in result.stdout
    assert len(publisher.sent) == 1
    topic, key, payload = publisher.sent[0]
    event = json.loads(payload)
    assert topic == readback_topic()
    assert key == "host-a"
    assert event["read_at"] == NOW.isoformat()
    assert event["covered"] == 1
    assert event["total"] == 2
    assert event["oldest_age_s"] == 300.0
    assert event["failed_services"] == {"host-b": 2.0}
    assert {h["host"]: h["state"] for h in event["hosts"]} == {
        "host-a": "READ",
        "host-b": "STALE",
    }


def test_readback_without_publish_sends_nothing(tmp_path: Path) -> None:
    _result, publisher = _run(tmp_path, publish_section=True, publish=False)
    assert publisher.sent == []  # control: the same run with publish sends one


def test_publish_without_an_overlay_publish_section_uses_the_contract_default_bus(
    tmp_path: Path,
) -> None:
    """A host whose overlay holds no bus settings still publishes: the contract carries the default parameters."""
    result, publisher = _run(tmp_path, publish_section=False)
    assert result.exit_code == 1
    assert f"PUBLISHED {readback_topic()}" in result.stdout
    assert len(publisher.sent) == 1


def test_contract_default_bus_settings_are_the_lane_bus_with_a_bounded_timeout() -> (
    None
):
    default = readback_publish_default()
    assert default.bus == "kafka"
    assert default.bus_lane
    assert 0 < default.timeout_s <= 60


def test_a_publisher_that_fails_is_indeterminate(tmp_path: Path) -> None:
    class _Broken:
        def publish(self, topic: str, key: str, payload: bytes) -> None:
            raise OSError("bus down")

    document = _document(tmp_path)
    document["publish"] = {"bus": "inmemory", "bus_lane": "dev", "timeout_s": 5}
    handler = HandlerObservabilityInstall(
        hosts=lambda _file: _table(["host-a", "host-b"]),
        get=_get({}),
        environ={},
        publisher=_Broken(),
    )
    result = handler.handle(
        ModelObservabilityInstallRequest(
            host_name="host-a",
            mode="readback",
            overlay_file=_write_overlay(tmp_path, document),
            publish=True,
        )
    )
    assert result.exit_code == 3
    assert "not published" in result.stderr


def test_contract_declares_the_topic_and_the_every_minute_schedule() -> None:
    contract = yaml.safe_load(
        (
            Path(__file__).parents[3]
            / "src/omnimarket/nodes/node_host_observability_install_effect/contract.yaml"
        ).read_text(encoding="utf-8")
    )
    assert readback_topic() in contract["externally_consumed_topics"]
    granted = {
        (grant["name"], grant["operation"])
        for entry in contract["broker_acl_grants"]
        for grant in entry["grants"]
    }
    assert (readback_topic(), "WRITE") in granted
    assert (readback_topic(), "DESCRIBE") in granted
    assert load_schedule().cadence.on_calendar == "*-*-* *:*:00"


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(command))
        return subprocess.CompletedProcess(list(command), 0, "", "")


def _install(tmp_path: Path, run: _Recorder, **kw: Any) -> Any:
    python = tmp_path / "venv/bin/python"
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text("#!/bin/sh\n")
    scheduler = ReadbackScheduler(
        schedule=load_schedule(), home=tmp_path / "home", run=run
    )
    return scheduler, scheduler.install(
        python=python,
        omni_root=tmp_path / "root",
        observer_host="host-a",
        overlay_file=tmp_path / "overlay.yaml",
        overlay_env="EXAMPLE_OVERLAY_ENV",
        path_env="/usr/bin",
        **kw,
    )


def test_install_writes_a_timer_that_runs_the_readback_with_publish_then_uninstall_removes_it(
    tmp_path: Path,
) -> None:
    run = _Recorder()
    scheduler, result = _install(tmp_path, run)
    assert result.exit_code == 0
    unit_dir = tmp_path / "home/.config/systemd/user"
    service = (unit_dir / "onex-host-observability-readback.service").read_text()
    timer = (unit_dir / "onex-host-observability-readback.timer").read_text()
    assert (
        "-m omnimarket.nodes.node_host_observability_install_effect readback --publish --host host-a"
        in service
    )
    assert "Environment=EXAMPLE_OVERLAY_ENV=" in service
    assert f"Environment=ONEX_WORKSPACE_CONFIG_ROOT={tmp_path / 'root'}\n" in service
    assert "OnCalendar=*-*-* *:*:00" in timer
    assert ["systemctl", "--user", "enable", "--now", scheduler.timer_name] in run.calls
    removed = scheduler.uninstall()
    assert removed.exit_code == 0
    assert not (unit_dir / scheduler.timer_name).exists()
    assert not (unit_dir / scheduler.service_name).exists()


def test_dry_run_writes_nothing_and_an_unsafe_path_is_refused(tmp_path: Path) -> None:
    run = _Recorder()
    _scheduler, result = _install(tmp_path, run, dry_run=True)
    assert result.exit_code == 0
    assert "ExecStart=" in result.stdout
    assert not (tmp_path / "home").exists()
    scheduler = ReadbackScheduler(
        schedule=load_schedule(), home=tmp_path / "home", run=run
    )
    refused = scheduler.install(
        python=tmp_path / "venv/bin/python",
        omni_root=tmp_path / "root dir",
        observer_host="host-a",
        overlay_file=tmp_path / "overlay.yaml",
        overlay_env="EXAMPLE_OVERLAY_ENV",
        path_env="/usr/bin",
    )
    assert refused.exit_code == 1
    assert "unit line" in refused.stderr
