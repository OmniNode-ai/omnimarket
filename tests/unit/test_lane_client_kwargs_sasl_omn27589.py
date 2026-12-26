# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane client settings carry the lane's SASL login to the consumer check's admin client (OMN-27589).

A runtime job holds its lane's identity in the environment and has no credential store, so the lane
credential resolver steps aside and the settings must take the login from there.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from omnimarket.nodes.node_lab_alarm.adapters.runtime_adapters import (
    lane_client_kwargs,
)
from omnimarket.nodes.node_lab_alarm.runtime_lab_alarm_conditions import (
    _delegation_consumer_client_config,
)

pytestmark = pytest.mark.unit

_USERNAME = "fixture-principal"
_PASSWORD = "fixture-value-not-a-credential"


def _declare_lane(
    root: Path, monkeypatch: pytest.MonkeyPatch, *, sasl: bool = True
) -> None:
    declaration = root / "config" / "lab" / "ci_bus_lanes.yaml"
    declaration.parent.mkdir(parents=True)
    transport = (
        "    security_protocol: SASL_PLAINTEXT\n    sasl_mechanism: SCRAM-SHA-256\n"
        if sasl
        else "    security_protocol: PLAINTEXT\n"
    )
    declaration.write_text(
        f"lanes:\n  dev:\n    broker: broker.invalid:19092\n{transport}",
        encoding="utf-8",
    )
    monkeypatch.delenv("OMNIBASE_PATH", raising=False)
    monkeypatch.setenv("HOME", str(root))  # no stored lane identity on this machine
    monkeypatch.setenv("OMNI_HOME", str(root))
    monkeypatch.setenv("ONEX_WORKSPACE_CONFIG_ROOT", str(root))
    monkeypatch.setenv("KAFKA_SASL_USERNAME", _USERNAME)
    monkeypatch.setenv("KAFKA_SASL_PASSWORD", _PASSWORD)


def test_admin_settings_carry_the_declared_lane_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _declare_lane(tmp_path, monkeypatch)

    kwargs = lane_client_kwargs("dev", 1000)

    assert kwargs["security_protocol"] == "SASL_PLAINTEXT"
    assert kwargs["sasl_mechanism"] == "SCRAM-SHA-256"
    assert kwargs.get("sasl_plain_username") == _USERNAME
    assert kwargs.get("sasl_plain_password") == _PASSWORD


def test_consumer_check_admin_client_receives_the_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _declare_lane(tmp_path, monkeypatch)
    overlay = cast(
        "Any", SimpleNamespace(bus=SimpleNamespace(bootstrap_servers=None, lane="dev"))
    )

    config = _delegation_consumer_client_config(overlay, 1.0)()

    assert config.get("sasl.username") == _USERNAME
    assert config.get("sasl.password") == _PASSWORD


def test_a_plaintext_lane_takes_no_ambient_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _declare_lane(tmp_path, monkeypatch, sasl=False)

    kwargs = lane_client_kwargs("dev", 1000)

    assert kwargs["security_protocol"] == "PLAINTEXT"
    assert "sasl_plain_username" not in kwargs
    assert "sasl_plain_password" not in kwargs
