# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Each host's alarm labels its own drainer by that host's own id, never a literal from the installer contract.

The installer wrote one literal pool host id into ``drainer.host`` of every host's alarm configuration while ``state_dir`` was the
host's own state root, so every lab host's drainer alarm named the Mac and shared one dedupe name (OMN-27826).
"""

from __future__ import annotations

import json
import socket
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.models.silent_failure_alarm import (
    ModelDrainerObservation,
    ModelDrainerRequest,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from omnimarket.nodes.node_silent_failure_alarm_compute.handlers.handler_drainer_alarm import (
    HandlerDrainerAlarm,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.models import (
    ModelSilentFailureAlarmOptions,
)
from tests.nodes.node_silent_failure_alarm_effect.test_host_table_aliases_omn22755 import (
    _table,
)

pytestmark = pytest.mark.unit

NAMES = {"x051": ["alpha-box"], "x053": ["beta-box", "Beta-Box.example.test"]}


def _load(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    hostname: str = "unlisted-box.local",
    table: bool = True,
    **declared: str,
) -> ModelSilentFailureAlarmOptions:
    document: dict[str, object] = {
        "registry_root": str(tmp_path),
        "drainer": {
            "host": "x900",
            "state_dir": str(tmp_path / ".onex_state"),
            "installer": str(tmp_path / "install-hook-emit-drainer.sh"),
            "home": str(tmp_path),
            "registry_root": str(tmp_path),
        },
        **declared,
    }
    if table:
        document["host_table"] = str(_table(tmp_path / "hosts.yaml", NAMES))
    config = tmp_path / "alarm.json"
    config.write_text(json.dumps(document))
    monkeypatch.setenv("ONEX_SILENT_FAILURE_ALARM_CONFIG", str(config))
    monkeypatch.setattr(socket, "gethostname", lambda: hostname)
    return ModelSilentFailureAlarmOptions.from_environment()


def test_alarm_labels_the_drainer_by_the_hosts_own_id_own_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    options = _load(tmp_path, monkeypatch, host_id="x051")
    assert options.drainer is not None
    assert options.drainer.host == "x051"


def test_alarm_labels_the_drainer_by_alias_or_short_hostname_hostname_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    aliased = _load(tmp_path, monkeypatch, hostname="Beta-Box.example.test")
    assert aliased.drainer is not None
    assert (aliased.host_id, aliased.drainer.host) == ("x053", "x053")
    bare = _load(tmp_path, monkeypatch, hostname="Unlisted-Box.local", table=False)
    assert bare.drainer is not None
    assert (bare.host_id, bare.drainer.host) == ("unlisted-box", "unlisted-box")


def test_installer_contract_declares_no_literal_host_contract_no_literal_host() -> None:
    document = load_units()["silent-failure-alarm"]["config_file"]["document"]
    drainer = document["drainer"]
    assert "host" not in drainer, drainer


def test_drainer_dead_row_names_the_raising_host_row_names_own_host() -> None:
    result = HandlerDrainerAlarm().handle(
        ModelDrainerRequest(
            now=datetime(2026, 12, 18, 3, 0, tzinfo=UTC),
            host="x051",
            before=ModelDrainerObservation(job_state="not-running"),
        )
    )
    assert "hosts=x051" in result.friction_cells
    assert "x051" in result.fix
    assert "the named host" not in result.fix
