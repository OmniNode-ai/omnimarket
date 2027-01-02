# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A server unit that names a GPU does not start without it (OMN-18925).

A server restarted while its card was gone served from the processor and still answered its health check. The installed
unit now asks for each declared card before every start, so the server stays down and routing reads it as not answering.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_host_installer_net_units.handlers.handler_net_units import (
    HandlerNetUnits,
)
from omnimarket.nodes.node_host_installer_net_units.models.model_net_units import (
    ModelNetUnitsRequest,
)

pytestmark = pytest.mark.unit

UUID = "GPU-7f8487bf-cfc5-5afd-a58c-03efa889c21f"


def _guard(card: str) -> str:
    return (
        f"ExecStartPre=/usr/bin/nvidia-smi --id={card}"
        " --query-gpu=uuid --format=csv,noheader"
    )


def _install(tmp_path: Path, payload: str) -> tuple[str, str]:
    overlay = tmp_path / "overlay"
    overlay.mkdir()
    unit = {
        "kind": "systemd-system-service",
        "platform": "linux",
        "hosts": ["pool-a"],
        "service": "chat.service",
        "files": [
            {
                "content": payload,
                "destination": "/etc/systemd/system/chat.service",
                "mode": "0644",
            }
        ],
    }
    (overlay / "units.yaml").write_text(
        yaml.safe_dump({"schema": "host_net_units.v1", "units": {"chat": unit}})
    )
    fs = tmp_path / "fs"
    (fs / "etc/systemd/system").mkdir(parents=True)

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, "active\n", "")

    handler = HandlerNetUnits(run=run, system=lambda: "Linux", sudo=[], fs_root=fs)
    result = handler.handle(
        ModelNetUnitsRequest(
            unit="chat", mode="install", host_name="pool-a", overlay_root=str(overlay)
        )
    )
    installed = (fs / "etc/systemd/system/chat.service").read_text()
    return result.status, installed


def _unit(environment: str) -> str:
    return f"[Service]\n{environment}ExecStartPre=/bin/true\nExecStart=/bin/serve\n"


@pytest.mark.parametrize(
    ("environment", "cards"),
    [
        (f"Environment=CUDA_VISIBLE_DEVICES={UUID}\n", [UUID]),
        ("Environment=CUDA_VISIBLE_DEVICES=1\n", ["1"]),
        ('Environment="A=b" "CUDA_VISIBLE_DEVICES=0,1"\n', ["0", "1"]),
        (
            "Environment=CUDA_VISIBLE_DEVICES=0\nEnvironment=CUDA_VISIBLE_DEVICES=1\n",
            ["1"],
        ),
    ],
)
def test_a_unit_that_names_a_card_asks_for_it_before_it_starts(
    tmp_path: Path, environment: str, cards: list[str]
) -> None:
    status, installed = _install(tmp_path, _unit(environment))

    lines = installed.splitlines()
    assert status == "success"
    guards = [line for line in lines if "nvidia-smi" in line]
    assert guards == [_guard(card) for card in cards]
    assert lines.index(guards[-1]) == lines.index("ExecStart=/bin/serve") - 1


@pytest.mark.parametrize(
    "environment",
    [
        "",
        "Environment=CUDA_VISIBLE_DEVICES=\n",
        "Environment=CUDA_VISIBLE_DEVICES=-1\n",
        "# Environment=CUDA_VISIBLE_DEVICES=1\n",
    ],
)
def test_a_unit_that_names_no_card_is_installed_as_written(
    tmp_path: Path, environment: str
) -> None:
    status, installed = _install(tmp_path, _unit(environment))

    assert status == "success"
    assert installed == _unit(environment)
