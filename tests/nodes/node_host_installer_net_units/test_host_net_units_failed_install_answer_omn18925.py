# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A failed unit install answers what it changed (OMN-18925).

The recorded case: a server unit naming a card that is not there. The installer wrote the unit file, enabled the
service and asked for a restart; the restart failed and systemd went on restarting it. The answer read
``changed: false`` with empty output, as if the host were untouched.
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
    ModelNetUnitsResult,
)

pytestmark = pytest.mark.unit

SERVICE = "chat.service"
PAYLOAD = (
    "[Service]\n"
    "Environment=CUDA_VISIBLE_DEVICES=GPU-00000000-0000-0000-0000-000000000000\n"
    "ExecStart=/bin/serve\n"
    "Restart=on-failure\n"
)
RESTART_STDERR = (
    f"Job for {SERVICE} failed because the control process exited with error code.\n"
)


class Host:
    """``systemctl`` as the recorded host answered it: every verb but ``failing`` succeeds."""

    def __init__(self, failing: str) -> None:
        self.failing = failing

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        verb = argv[1]
        if verb == self.failing:
            return subprocess.CompletedProcess(argv, 1, "", RESTART_STDERR)
        if verb == "is-active":
            return subprocess.CompletedProcess(argv, 3, "activating\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")


def _handler(tmp_path: Path, failing: str) -> tuple[HandlerNetUnits, Path]:
    fs = tmp_path / "fs"
    (fs / "etc/systemd/system").mkdir(parents=True)
    handler = HandlerNetUnits(
        run=Host(failing), system=lambda: "Linux", sudo=[], fs_root=fs
    )
    return handler, fs / "etc/systemd/system" / SERVICE


def _request(tmp_path: Path, mode: str = "install") -> ModelNetUnitsRequest:
    overlay = tmp_path / "overlay"
    overlay.mkdir(exist_ok=True)
    unit = {
        "kind": "systemd-system-service",
        "platform": "linux",
        "hosts": ["pool-a"],
        "service": SERVICE,
        "files": [
            {
                "content": PAYLOAD,
                "destination": f"/etc/systemd/system/{SERVICE}",
                "mode": "0644",
            }
        ],
    }
    (overlay / "units.yaml").write_text(
        yaml.safe_dump({"schema": "host_net_units.v1", "units": {"chat": unit}})
    )
    return ModelNetUnitsRequest.model_validate(
        {
            "unit": "chat",
            "mode": mode,
            "host_name": "pool-a",
            "overlay_root": str(overlay),
        }
    )


def _assert_failed(result: ModelNetUnitsResult) -> None:
    assert (result.status, result.exit_code) == ("failure", 1)


def test_failed_restart_answers_the_write_the_enable_and_the_restart(
    tmp_path: Path,
) -> None:
    handler, installed = _handler(tmp_path, failing="restart")

    result = handler.handle(_request(tmp_path))

    _assert_failed(result)
    assert installed.exists()
    assert result.changed is True
    assert f"wrote {installed}" in result.stdout
    assert "systemctl daemon-reload" in result.stdout
    assert f"systemctl enable {SERVICE}" in result.stdout
    assert f"asked systemctl restart {SERVICE}" in result.stdout
    assert RESTART_STDERR.strip() in result.stderr


def test_failed_enable_does_not_claim_the_enable_or_a_restart(tmp_path: Path) -> None:
    handler, installed = _handler(tmp_path, failing="enable")

    result = handler.handle(_request(tmp_path))

    _assert_failed(result)
    assert result.changed is True
    assert f"wrote {installed}" in result.stdout
    assert "systemctl enable" not in result.stdout
    assert "systemctl restart" not in result.stdout


def test_a_failure_before_any_change_answers_unchanged(tmp_path: Path) -> None:
    handler, installed = _handler(tmp_path, failing="")
    installed.mkdir()  # the installed path cannot be read as a file

    result = handler.handle(_request(tmp_path))

    _assert_failed(result)
    assert result.changed is False
    assert result.stdout == ""


def test_the_next_request_does_not_answer_the_last_ones_changes(
    tmp_path: Path,
) -> None:
    handler, installed = _handler(tmp_path, failing="restart")
    handler.handle(_request(tmp_path))
    installed.unlink()
    installed.mkdir()

    result = handler.handle(_request(tmp_path))

    assert result.changed is False
    assert result.stdout == ""
