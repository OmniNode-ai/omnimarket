# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A reinstall of the card power cap unit installs the limit the settings store holds (OMN-28167).

On 2026-12-25 a lab card was lowered to 300 W for heat while the units file still carried 500, so a reinstall would have
put 500 back. Every file below carries 500 and the store holds 300.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import JsonValue

from omnimarket.handlers.overlay_store import gpu_power_limits
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayStoreUnansweredError,
)
from omnimarket.models.model_gpu_power_limits import (
    ModelGpuPowerLimitsOverlay,
)
from omnimarket.nodes.node_host_installer_net_units.handlers import handler_net_units
from omnimarket.nodes.node_host_installer_net_units.handlers.handler_net_units import (
    POWER_LIMITS_OVERLAY_ID,
    HandlerNetUnits,
)
from omnimarket.nodes.node_host_installer_net_units.models.model_net_units import (
    ModelNetUnitsRequest,
    ModelNetUnitsResult,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

CARD = "Example GPU 9000"
DESTINATION = "/etc/systemd/system/gpu-power-caps.service"
TEMPLATE = '[Service]\nType=oneshot\nExecStart=/bin/cap "__GPU_NAME_0__" __WATTS_0__\n'
HOSTS: list[JsonValue] = [{"name": "pool-a", "cards": [{"name": CARD, "watts": 300}]}]


def limits() -> ModelGpuPowerLimitsOverlay:
    return ModelGpuPowerLimitsOverlay.model_validate({"hosts": HOSTS})


def rendered(watts: str) -> str:
    return TEMPLATE.replace("__GPU_NAME_0__", CARD).replace("__WATTS_0__", watts)


def install(
    tmp_path: Path,
    reader: Callable[[], ModelGpuPowerLimitsOverlay] = limits,
    *,
    file_watts: str | None = "500",
    pin: str | None = None,
    render: str = "values",
) -> tuple[ModelNetUnitsResult, Path]:
    overlay = tmp_path / "overlay"
    overlay.mkdir(exist_ok=True)
    values = {"GPU_NAME_0": CARD}
    if file_watts is not None:
        values["WATTS_0"] = file_watts
    pinned = rendered(file_watts or "__WATTS_0__")
    unit: dict[str, Any] = {
        "kind": "systemd-system-service",
        "platform": "linux",
        "hosts": ["pool-a"],
        "service": "gpu-power-caps.service",
        "files": [
            {
                "destination": DESTINATION,
                "mode": "0644",
                "content": TEMPLATE,
                "sha256": pin or hashlib.sha256(pinned.encode()).hexdigest(),
                "render": render,
                "values": values,
            }
        ],
    }
    (overlay / "units.yaml").write_text(
        yaml.safe_dump({"schema": "host_net_units.v1", "units": {"caps": unit}})
    )

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if argv[0] == "install":
            Path(argv[-1]).write_bytes(Path(argv[-2]).read_bytes())
        return subprocess.CompletedProcess(argv, 0, "enabled\nactive\n", "")

    fs = tmp_path / "host"
    (fs / "etc/systemd/system").mkdir(parents=True, exist_ok=True)
    result = HandlerNetUnits(
        run=run,
        system=lambda: "Linux",
        sudo=[],
        fs_root=fs,
        power_limits_reader=reader,
    ).handle(
        ModelNetUnitsRequest(
            unit="caps",
            mode="install",
            host_name="pool-a",
            overlay_root=str(overlay),
        )
    )
    return result, fs / DESTINATION.lstrip("/")


def test_the_store_limit_is_installed_over_the_number_in_the_file(
    tmp_path: Path,
) -> None:
    result, unit = install(tmp_path)
    assert unit.exists(), result
    assert unit.read_text() == rendered("300")


def test_a_file_that_carries_no_number_installs_the_store_limit(tmp_path: Path) -> None:
    result, unit = install(tmp_path, file_watts=None)
    assert unit.exists(), result
    assert unit.read_text() == rendered("300")


def test_the_files_own_pin_is_still_checked(tmp_path: Path) -> None:
    result, unit = install(tmp_path, pin="0" * 64)
    assert (result.status, result.reason) == ("refused", "digest-mismatch")
    assert not unit.exists()


@pytest.mark.parametrize(
    "hosts",
    [
        [{"name": "pool-b", "cards": [{"name": CARD, "watts": 300}]}],
        [{"name": "pool-a", "cards": [{"name": "Other GPU", "watts": 300}]}],
    ],
)
def test_a_card_with_no_stored_limit_is_refused(
    tmp_path: Path, hosts: list[JsonValue]
) -> None:
    result, unit = install(
        tmp_path,
        lambda: ModelGpuPowerLimitsOverlay.model_validate({"hosts": hosts}),
    )
    assert (result.status, result.reason) == ("refused", "power-limit-unset")
    assert not unit.exists()


def test_an_unanswered_store_is_refused(tmp_path: Path) -> None:
    def unanswered() -> ModelGpuPowerLimitsOverlay:
        raise NodeOverlayStoreUnansweredError(
            "no answer", overlay_id=POWER_LIMITS_OVERLAY_ID
        )

    result, unit = install(tmp_path, unanswered)
    assert (result.status, result.reason) == ("refused", "power-limits-unread")
    assert not unit.exists()


def test_a_unit_that_is_not_a_values_template_is_refused(tmp_path: Path) -> None:
    result, unit = install(tmp_path, render="")
    assert (result.status, result.reason) == ("refused", "power-limit-not-templated")
    assert not unit.exists()


class _Store:
    def __init__(self) -> None:
        self.asked: list[str] = []

    async def read_current(self, overlay_id: str) -> dict[str, Any]:
        self.asked.append(overlay_id)
        return {"document": {"hosts": HOSTS}}


def test_the_default_reader_reads_the_store_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _Store()
    monkeypatch.setattr(
        gpu_power_limits, "declared_store_from_inputs", lambda _overlay_id: store
    )
    result, unit = install(tmp_path, handler_net_units.read_power_limits)
    assert unit.exists(), result
    assert unit.read_text() == rendered("300")
    assert store.asked == [POWER_LIMITS_OVERLAY_ID]


def request(value: list[JsonValue]) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest(
        overlay_id=POWER_LIMITS_OVERLAY_ID, key="hosts", value=value, actor=ACTOR
    )


@pytest.mark.asyncio
async def test_what_the_declared_set_writes_is_what_is_installed(
    tmp_path: Path,
) -> None:
    handler, bus, _ = build({})
    result = await handler.handle(request(HOSTS))
    ((_, value),) = bus.on(result.loaded_topic)
    document = json.loads(value)["document"]

    installed, unit = install(
        tmp_path, lambda: ModelGpuPowerLimitsOverlay.model_validate(document)
    )
    assert unit.exists(), installed
    assert unit.read_text() == rendered("300")


@pytest.mark.asyncio
async def test_a_limit_of_zero_is_not_stored() -> None:
    handler, bus, _ = build({})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(
            request([{"name": "pool-a", "cards": [{"name": CARD, "watts": 0}]}])
        )
    assert bus.published == []
