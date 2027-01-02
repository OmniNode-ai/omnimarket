# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18925: the long-running unit of the graphics card watcher, its loop, and its alarm over the lab alarm delivery."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import cast

import pytest
from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from omnimarket.nodes.node_host_thermal_observe_effect.handlers import (
    handler_host_gpu_watch as watch,
)
from omnimarket.nodes.node_host_thermal_observe_effect.models.model_host_gpu_watch import (
    ModelHostGpuWatchRequest,
    ModelHostGpuWatchResult,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units import (
    Recorder,
    make_checkout,
    request,
)

pytestmark = pytest.mark.unit

UNIT = "host-gpu-watch-systemd"
HANDLER = "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units"
LINUX_PYTHON = "/usr/bin/python3.12"


def test_the_unit_renders_as_a_long_running_service_that_starts_at_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        f"{HANDLER}.interpreter_present", lambda path: path == LINUX_PYTHON
    )
    monkeypatch.setattr(
        shutil, "which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )
    unit = load_units()[UNIT]
    branch = tmp_path / "branch"
    revision = make_checkout(branch, entry=unit["entry_file"])

    result = HandlerRegistryUnits(Recorder()).handle(
        request(
            tmp_path,
            unit=UNIT,
            mode="dry-run",
            project_path=str(branch),
            expected_revision=revision,
        )
    )

    assert result.status == "success", result.stderr
    assert "Type=simple" in result.rendered
    assert "Restart=on-failure" in result.rendered
    assert unit["module"] in result.rendered


def test_the_loop_samples_on_the_contract_interval_and_beats_once_a_minute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [0.0]
    slept: list[float] = []
    beats: list[int] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    class Container:
        def get_service_optional(self, _: type) -> watch.GpuWatchPorts:
            return watch.GpuWatchPorts(alarm=None, clock=lambda: now[0], sleep=sleep)

    def sample(_: object, request: ModelHostGpuWatchRequest) -> ModelHostGpuWatchResult:
        now[0] += 1.0
        return ModelHostGpuWatchResult("t", request.host, (), (), "ok", "", ())

    monkeypatch.setattr(watch.HandlerHostGpuWatch, "_sample", sample)
    monkeypatch.setattr(
        watch, "write_tick_heartbeat", lambda *_, **kw: beats.append(kw["code"])
    )
    config = watch.gpu_watch_config()

    watch.HandlerHostGpuWatch(cast("ModelONEXContainer", Container())).handle(
        ModelHostGpuWatchRequest(host="host-a", state_dir=tmp_path, samples=13)
    )

    assert config["interval_s"] == 5
    assert slept == [4.0] * 12
    assert len(beats) == 2


def test_the_probe_answers_without_a_state_directory(
    capsys: pytest.CaptureFixture[str],
) -> None:
    request_ = watch.request_from_argv(["--probe"])
    handler = watch.HandlerHostGpuWatch(cast("ModelONEXContainer", object()))

    assert handler.handle(request_).exit_code == 0
    assert json.loads(capsys.readouterr().out) == {"status": "probe_ok"}


def test_the_units_command_line_runs_until_it_is_stopped(tmp_path: Path) -> None:
    served = watch.request_from_argv(
        ["--omni-home", "/r", "--state-dir", str(tmp_path)]
    )

    assert (served.samples, served.probe, served.state_dir) == (None, False, tmp_path)
    assert watch.request_from_argv(["--state-dir", "/s", "--once"]).samples == 1


def test_the_alarm_is_the_gpu_xid79_condition_of_the_lab_alarm_delivery() -> None:
    sent: list[ModelLabAlarmDeliveryRequest] = []
    alarm = watch.DeliveryGpuAlarm(lambda request: sent.append(request) or "")

    assert alarm.raised("host-a:0000:03:00.0", "Xid 79") == ""
    assert alarm.cleared("host-a:0000:03:00.0", "booted again") == ""

    assert [(r.condition, r.outcome) for r in sent] == [
        ("gpu_xid79", EnumDeliveryCondition.ALARM),
        ("gpu_xid79", EnumDeliveryCondition.OK),
    ]
    assert sent[0].alarms[0].subject == "host-a:0000:03:00.0"


def test_a_delivery_that_raises_is_a_failure_string() -> None:
    def broken(_: ModelLabAlarmDeliveryRequest) -> str:
        raise OSError("no overlay")

    assert watch.DeliveryGpuAlarm(broken).raised("s", "Xid 79") == "OSError"
