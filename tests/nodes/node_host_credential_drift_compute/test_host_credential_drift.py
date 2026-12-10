# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host credential drift read names each undeclared cred_localinstall_ row (OMN-21148)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

import omnimarket.nodes.node_host_credential_drift_compute as node_package
from omnimarket.inference.local_byok_credential_adapter import (
    register_local_byok_credential,
)
from omnimarket.nodes.node_host_credential_drift_compute.handlers.handler_host_credential_drift import (
    HOST_MISMATCH,
    HandlerHostCredentialDrift,
)
from omnimarket.nodes.node_host_credential_drift_compute.handlers.measure_local_refs import (
    local_install_credential_refs,
)
from omnimarket.nodes.node_host_credential_drift_compute.models.model_host_credential_drift import (
    EnumCredentialDriftVerdict,
    ModelCredentialDriftCommand,
)

STALE = "cred_localinstall_openrouter_0123456789abcdef0123456789abcdef"


def _command(
    measured: tuple[str, ...], declared: tuple[str, ...] = (), host: str = "h051"
) -> ModelCredentialDriftCommand:
    return ModelCredentialDriftCommand(
        correlation_id="c1",
        declared_host="h051",
        measured_host=host,
        declared_local_refs=declared,
        measured_local_refs=measured,
    )


def test_an_undeclared_row_is_named_and_reads_not_working() -> None:
    result = HandlerHostCredentialDrift().handle(_command((STALE,)))
    assert result.verdict is EnumCredentialDriftVerdict.NOT_WORKING
    assert [f.secret_ref for f in result.findings] == [STALE]


def test_a_declared_row_and_other_tenant_rows_read_working() -> None:
    result = HandlerHostCredentialDrift().handle(
        _command((STALE, "cred_cli-run-a_openrouter_aa"), declared=(STALE,))
    )
    assert result.verdict is EnumCredentialDriftVerdict.WORKING
    assert result.findings == ()


def test_another_hosts_measurement_is_refused() -> None:
    with pytest.raises(ValueError, match=HOST_MISMATCH):
        HandlerHostCredentialDrift().handle(_command((STALE,), host="h053"))


def test_measured_names_come_from_the_database_without_values(tmp_path: Path) -> None:
    db = tmp_path / "delegation.sqlite"
    ref = register_local_byok_credential("openrouter", "placeholder-key", db_path=db)
    assert local_install_credential_refs(db_path=db) == (ref,)
    assert local_install_credential_refs(db_path=tmp_path / "absent.sqlite") == ()


def test_contract_wires_the_requested_topic_to_the_terminal_event() -> None:
    contract = yaml.safe_load(
        (Path(node_package.__file__).parent / "contract.yaml").read_text()
    )
    topics = contract["topics"]
    assert contract["event_bus"]["subscribe_topics"] == [
        topics["host_credential_drift_requested"]
    ]
    assert contract["terminal_event"] == topics["host_credential_drift_run_completed"]

    assert (
        contract["terminal_event"]
        == "onex.evt.omnimarket.host-credential-drift-run-completed.v1"
    )
