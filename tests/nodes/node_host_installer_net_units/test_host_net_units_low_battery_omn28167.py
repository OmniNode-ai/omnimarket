# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A UPS that flags "low battery" while full and on mains must not stop its host at the next mains dip (OMN-28167).

On 2026-12-25 a lab host's UPS, at 100 percent and on mains, had raised its low-battery flag because a busy graphics card
took the runtime estimate under the unit's default of 300 s. A mains dip followed and the host stopped in the same second.

``stops`` below is the documented rule of the driver and the monitor, applied to the file the installer really wrote:
ups.conf(5), "ignorelb": the unit's flag is ignored and the battery is low when battery.charge < battery.charge.low or
battery.runtime < battery.runtime.low; upsmon(8): a host stops when its UPS is on battery and its battery is low.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

import pytest
import yaml
from pydantic import JsonValue, ValidationError

from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayStoreUnansweredError,
)
from omnimarket.nodes.node_host_installer_net_units.handlers.handler_net_units import (
    HandlerNetUnits,
)
from omnimarket.nodes.node_host_installer_net_units.models.model_net_units import (
    ModelNetUnitsRequest,
    ModelNetUnitsResult,
)
from omnimarket.nodes.node_host_installer_net_units.models.model_nut_low_battery import (
    ModelNutLowBatteryOverlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

UPS_CONF = "maxretry = 3\n\n[ups]\n    driver = usbhid-ups\n    port = auto\n"
HOSTS: list[JsonValue] = [
    {
        "name": "pool-a",
        "charge_low_percent": 30,
        "runtime_low_seconds": 200,
        "stop_seconds": 73,
    }
]


class Reading(NamedTuple):
    on_battery: bool
    unit_flags_low: bool
    charge: int
    runtime: int


BUSY_ON_MAINS = Reading(on_battery=False, unit_flags_low=True, charge=100, runtime=290)
DIP = BUSY_ON_MAINS._replace(on_battery=True)


def stops(ups_conf: str, readings: list[Reading]) -> bool:
    lines = [line.strip() for line in ups_conf.splitlines()]
    options = dict(line.split(" = ", 1) for line in lines if " = " in line)

    def low(reading: Reading) -> bool:
        if "ignorelb" not in lines:
            return reading.unit_flags_low
        return reading.charge < int(
            options["override.battery.charge.low"]
        ) or reading.runtime < int(options["override.battery.runtime.low"])

    return any(reading.on_battery and low(reading) for reading in readings)


def limits(overlay_id: str) -> ModelNutLowBatteryOverlay:
    assert overlay_id == "nut_ups_limits"
    return ModelNutLowBatteryOverlay.model_validate({"hosts": HOSTS})


def install(
    tmp_path: Path,
    reader: Callable[[str], ModelNutLowBatteryOverlay] = limits,
    *,
    content: str = UPS_CONF,
    mode: str = "install",
) -> tuple[ModelNetUnitsResult, Path]:
    overlay = tmp_path / "overlay"
    overlay.mkdir(exist_ok=True)
    unit: dict[str, Any] = {
        "kind": "nut-config",
        "platform": "linux",
        "hosts": ["pool-a"],
        "service": "nut.target",
        "files": [
            {
                "destination": "/etc/nut/ups.conf",
                "mode": "0640",
                "content": content,
                "sha256": hashlib.sha256(content.encode()).hexdigest(),
            }
        ],
    }
    (overlay / "units.yaml").write_text(
        yaml.safe_dump({"schema": "host_net_units.v1", "units": {"ups": unit}})
    )

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if argv[0] == "install":
            Path(argv[-1]).write_bytes(Path(argv[-2]).read_bytes())
        return subprocess.CompletedProcess(argv, 0, "active\n", "")

    fs = tmp_path / "host"
    (fs / "etc/nut").mkdir(parents=True, exist_ok=True)
    result = HandlerNetUnits(
        run=run,
        system=lambda: "Linux",
        sudo=[],
        fs_root=fs,
        low_battery_reader=reader,
    ).handle(
        ModelNetUnitsRequest.model_validate(
            {
                "unit": "ups",
                "mode": mode,
                "host_name": "pool-a",
                "overlay_root": str(overlay),
            }
        )
    )
    return result, fs / "etc/nut/ups.conf"


def test_the_incident_the_units_own_flag_stops_the_host_at_a_two_second_dip() -> None:
    assert stops(UPS_CONF, [BUSY_ON_MAINS, DIP, BUSY_ON_MAINS])


def test_a_dip_with_the_flag_up_and_a_full_battery_stops_nothing(
    tmp_path: Path,
) -> None:
    result, installed = install(tmp_path)
    assert result.status == "success", result.stderr
    assert not stops(installed.read_text(), [BUSY_ON_MAINS, DIP, BUSY_ON_MAINS])


@pytest.mark.parametrize(
    "last",
    [
        Reading(on_battery=True, unit_flags_low=False, charge=55, runtime=199),
        Reading(on_battery=True, unit_flags_low=False, charge=29, runtime=900),
    ],
    ids=["runtime-under-the-limit", "charge-under-the-limit"],
)
def test_a_real_outage_stops_the_host_under_either_limit(
    tmp_path: Path, last: Reading
) -> None:
    _, installed = install(tmp_path)
    draining = [DIP, DIP._replace(charge=70, runtime=240)]
    assert not stops(installed.read_text(), draining)
    assert stops(installed.read_text(), [*draining, last])


def test_the_file_is_the_pinned_template_and_the_stored_limits(tmp_path: Path) -> None:
    _, installed = install(tmp_path)
    assert installed.read_text() == (
        UPS_CONF + "    ignorelb\n"
        "    override.battery.charge.low = 30\n"
        "    override.battery.runtime.low = 200\n"
    )
    again, _ = install(tmp_path)
    assert again.status == "success"
    assert not again.changed


def unanswered(overlay_id: str) -> ModelNutLowBatteryOverlay:
    raise NodeOverlayStoreUnansweredError("no answer", overlay_id=overlay_id)


def broken_bus(overlay_id: str) -> ModelNutLowBatteryOverlay:
    raise ConnectionError(overlay_id)


def other_host(overlay_id: str) -> ModelNutLowBatteryOverlay:
    return ModelNutLowBatteryOverlay.model_validate(
        {
            "hosts": [
                {
                    "name": "pool-b",
                    "charge_low_percent": 30,
                    "runtime_low_seconds": 200,
                    "stop_seconds": 73,
                }
            ]
        }
    )


@pytest.mark.parametrize(
    ("reader", "content", "reason"),
    [
        (unanswered, UPS_CONF, "low-battery-limits-unread"),
        (broken_bus, UPS_CONF, "low-battery-limits-unread"),
        (other_host, UPS_CONF, "low-battery-limits-unset"),
        (limits, UPS_CONF + "\n[second]\n", "ups-section-ambiguous"),
    ],
)
def test_a_host_without_readable_limits_is_refused_and_keeps_its_file(
    tmp_path: Path,
    reader: Callable[[str], ModelNutLowBatteryOverlay],
    content: str,
    reason: str,
) -> None:
    result, installed = install(tmp_path, reader, content=content)
    assert (result.status, result.reason) == ("refused", reason)
    assert not installed.exists()


def test_uninstall_needs_no_limits(tmp_path: Path) -> None:
    _, installed = install(tmp_path)
    result, _ = install(tmp_path, unanswered, mode="uninstall")
    assert result.status == "success", result.stderr
    assert not installed.exists()


def test_a_runtime_limit_under_twice_the_stop_time_is_refused() -> None:
    row = {
        "name": "pool-a",
        "charge_low_percent": 30,
        "runtime_low_seconds": 145,
        "stop_seconds": 73,
    }
    with pytest.raises(ValidationError, match="twice stop_seconds"):
        ModelNutLowBatteryOverlay.model_validate({"hosts": [row]})
    row["runtime_low_seconds"] = 146
    assert ModelNutLowBatteryOverlay.model_validate({"hosts": [row]})
    with pytest.raises(ValidationError, match="declared once"):
        ModelNutLowBatteryOverlay.model_validate({"hosts": [row, row]})


def setting(value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {
            "overlay_id": "nut_ups_limits",
            "key": "hosts",
            "value": value,
            "actor": ACTOR,
        }
    )


async def test_the_limits_are_a_declared_setting() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(setting(HOSTS))
    row = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert row["document"] == {"hosts": HOSTS}

    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(setting([]))
    assert bus.published == []
