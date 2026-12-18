# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The alarm labels the drainer it watches by this host's own id, never a literal from the contract (OMN-27826)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.silent_failure_alarm import (
    ModelDrainerObservation,
    ModelDrainerRequest,
)
from omnimarket.nodes.node_silent_failure_alarm_compute.handlers.handler_drainer_alarm import (
    HandlerDrainerAlarm,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.models import (
    ModelSilentFailureAlarmOptions,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.models import (
    model_silent_failure_alarm_options as options_module,
)

pytestmark = pytest.mark.unit

CONTRACT = Path("src/omnimarket/nodes/node_host_installer_registry_units/contract.yaml")


def _load(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    drainer_host: str | None,
    host_id: str | None,
    hostname: str = "unnamed.local",
    aliases: dict[str, list[str]] | None = None,
) -> ModelSilentFailureAlarmOptions:
    drainer: dict[str, Any] = {
        "state_dir": str(tmp_path / "state"),
        "installer": str(tmp_path / "install.sh"),
        "home": str(tmp_path),
        "registry_root": str(tmp_path),
    }
    if drainer_host is not None:
        drainer["host"] = drainer_host
    document: dict[str, Any] = {
        "registry_root": str(tmp_path),
        "drainer": drainer,
        "host_aliases": aliases or {},
    }
    if host_id is not None:
        document["host_id"] = host_id
    config = tmp_path / "config.json"
    config.write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setenv("ONEX_SILENT_FAILURE_ALARM_CONFIG", str(config))
    monkeypatch.setattr(options_module.socket, "gethostname", lambda: hostname)
    options = ModelSilentFailureAlarmOptions.from_environment()
    assert options.drainer is not None
    return options


def test_own_host_replaces_a_literal_from_the_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    options = _load(tmp_path, monkeypatch, drainer_host="pool-a", host_id="pool-b")
    assert options.drainer is not None
    assert options.drainer.host == "pool-b"


def test_own_host_declared_without_a_literal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    options = _load(tmp_path, monkeypatch, drainer_host=None, host_id="pool-c")
    assert options.drainer is not None
    assert options.drainer.host == "pool-c"


def test_hostname_fallback_resolves_the_pool_id_through_aliases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    options = _load(
        tmp_path,
        monkeypatch,
        drainer_host=None,
        host_id=None,
        hostname="BoxTwo.local",
        aliases={"pool-b": ["boxtwo"], "pool-c": ["boxthree"]},
    )
    assert options.drainer is not None
    assert options.drainer.host == "pool-b"


def test_hostname_fallback_without_an_alias_uses_the_short_hostname(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    options = _load(
        tmp_path,
        monkeypatch,
        drainer_host=None,
        host_id=None,
        hostname="Studio.local",
        aliases={"pool-b": ["boxtwo"]},
    )
    assert options.drainer is not None
    assert options.drainer.host == "studio"


def _drainer_blocks(node: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "drainer" and isinstance(value, dict) and "state_dir" in value:
                found.append(value)
            found.extend(_drainer_blocks(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(_drainer_blocks(item))
    return found


def test_contract_no_literal_host_in_the_alarm_drainer_block() -> None:
    blocks = _drainer_blocks(yaml.safe_load(CONTRACT.read_text(encoding="utf-8")))
    assert blocks, "the alarm drainer block was not found"
    assert all("host" not in block for block in blocks)


def test_row_names_own_host_in_hosts_and_in_the_fix_text() -> None:
    for observation in (
        ModelDrainerObservation(job_state="not-running", status_readable=False),
        ModelDrainerObservation(
            job_state="running",
            interpreter_present=True,
            last_cycle_at=datetime(2026, 12, 18, 2, 0, tzinfo=UTC),
            last_publish_at=datetime(2026, 12, 17, 2, 0, tzinfo=UTC),
            journal_depth=50,
        ),
    ):
        result = HandlerDrainerAlarm().handle(
            ModelDrainerRequest(
                now=datetime(2026, 12, 18, 2, 5, tzinfo=UTC),
                host="pool-b",
                before=observation,
            )
        )
        assert result.state == "DEAD"
        assert "hosts=pool-b " in result.friction_cells
        assert "pool-b" in result.fix
        assert "named host" not in result.fix
        assert "pool-a" not in result.friction_cells
