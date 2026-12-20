# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Scenario R8 reads its dev readiness host from a declared overlay setting (OMN-27653).

The bare ``ONEX_DEV_READINESS_HOST`` variable is declared by no host, so the R8 unit refused every tick with
``dev readiness host is not configured``. The R8 overlay document now carries the declared ``dev_readiness_host``
setting and the run reads it through the overlay reader. A run with the variable unset and the overlay naming a host reaches
the readiness read; a run with neither refuses and names the setting.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from omnimarket.handlers import delegation_readiness_scenario
from omnimarket.models.model_delegation_scenario import EnumScenarioTrigger
from omnimarket.models.overlay_keys.model_overlay_documents import (
    ModelLabHostRow,
    ModelLabHostsTable,
)
from omnimarket.nodes.node_delegation_scenario_r8_effect.handlers.handler_scenario_r8 import (
    NODE_NAME,
    build_runner,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    CommandLedgerAppender,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import ModelAppendOutcome

pytestmark = pytest.mark.unit

SETTING = "dev_readiness_host"
LEGACY_VARIABLE = "ONEX_DEV_READINESS_HOST"


def _overlay_environment(tmp_path: Path, host: str | None) -> dict[str, str]:
    """An environment with no legacy variable, naming an overlay root whose R8 document names ``host`` (when given)."""
    root = tmp_path / "settings_roots"
    (root / NODE_NAME).mkdir(parents=True)
    document: dict[str, object] = {
        "secret_store": {
            "provider": "infisical",
            "address": "http://127.0.0.1:1",
            "project_id": "00000000-0000-0000-0000-000000000000",
            "environment": "dev",
            "identity_file": ".omnibase/.env",
            "client_id_ref": "INFISICAL_CLIENT_ID",
            "client_secret_ref": "INFISICAL_CLIENT_SECRET",
            "root_folder": "/",
        }
    }
    if host is not None:
        document[SETTING] = host
    (root / NODE_NAME / "overlay.yaml").write_text(
        yaml.safe_dump(document), encoding="utf-8"
    )
    environment = {
        "OMNI_HOME": str(tmp_path),
        "ONEX_LEDGER_BUS_APPEND_COMMAND": "test-append",
        "ONEX_SKILL_OVERLAY_ROOTS": str(root),
    }
    assert LEGACY_VARIABLE not in environment
    return environment


def _accept_ledger_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    def append(_self: object, _row: str, _request_id: str) -> ModelAppendOutcome:
        return ModelAppendOutcome(status="accepted")

    monkeypatch.setattr(CommandLedgerAppender, "append", append)


def test_a_run_with_the_variable_unset_and_the_overlay_naming_a_host_reaches_the_readiness_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = {"now": 0.0}
    probed: list[str] = []

    def sleep(seconds: float) -> None:
        clock["now"] += seconds

    def probe(url: str, timeout: float) -> bool:
        probed.append(url)
        return False

    hosts = ModelLabHostsTable(
        hosts=(ModelLabHostRow(name="dev-host-a", target="dev.example.test"),)
    )
    monkeypatch.delenv(LEGACY_VARIABLE, raising=False)
    monkeypatch.setattr(
        delegation_readiness_scenario,
        "time",
        SimpleNamespace(monotonic=lambda: clock["now"], sleep=sleep),
    )
    monkeypatch.setattr(
        delegation_readiness_scenario, "resolve_lab_hosts_table", lambda _: hosts
    )
    monkeypatch.setattr(delegation_readiness_scenario, "_probe_ready", probe)
    _accept_ledger_rows(monkeypatch)

    runner = build_runner(
        _overlay_environment(tmp_path, "dev-host-a"),
        trigger=EnumScenarioTrigger.SCHEDULE,
        check_dev_ready=True,
        settings_store=None,
    )
    result = runner.run()

    assert probed
    assert set(probed) == {"http://dev.example.test:8085/ready"}
    assert result.detail == "dev-not-ready"


def test_a_run_with_neither_the_variable_nor_the_overlay_host_refuses_naming_the_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(LEGACY_VARIABLE, raising=False)
    _accept_ledger_rows(monkeypatch)

    runner = build_runner(
        _overlay_environment(tmp_path, None),
        trigger=EnumScenarioTrigger.SCHEDULE,
        check_dev_ready=True,
        settings_store=None,
    )

    with pytest.raises(RuntimeError, match=SETTING):
        runner.run()
