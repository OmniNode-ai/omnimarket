# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation check regression scan names the setting its ledger read lacks (OMN-27072).

On the dev runtime the scan's ledger read command exited 1 and the scan reported only ``ledger read:
read-command-exit-1:ProtocolConfigurationError``. The read command's own stderr, ``Error: Work-ledger read refused
(ProtocolConfigurationError)``, is recorded here as the command a stand-in prints.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.nodes.node_delegation_check_transition_effect.adapters.change_sources import (
    LedgerMarkerChangeSource,
)
from omnimarket.nodes.node_delegation_check_transition_effect.adapters.claims import (
    LedgerClaimHolders,
)
from omnimarket.nodes.node_delegation_check_transition_effect.models.model_regression import (
    EnumChangeKind,
    ModelChangeMarker,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    CommandLedgerRowSource,
    LedgerRouteError,
    build_row_source,
)
from omnimarket.nodes.node_reading_writer_effect.overlay import (
    ModelCommandLedgerReadRoute,
)

NOW = datetime(2026, 12, 9, 10, 5, tzinfo=UTC)
RECORDED_STDERR = "Error: Work-ledger read refused (ProtocolConfigurationError)"
SETTING = "ONEX_LEDGER_BUS_READ_COMMAND"
CREDENTIAL_NAMES = ("KAFKA_SASL_USERNAME", "KAFKA_SASL_PASSWORD")


def _recorded_refusal_source() -> CommandLedgerRowSource:
    """The read command as it ran on the dev runtime: exit 1, the recorded refusal on stderr, nothing on stdout."""
    script = (
        "import sys; sys.stdin.read(); "
        f"sys.stderr.write({RECORDED_STDERR!r} + chr(10)); sys.exit(1)"
    )
    return CommandLedgerRowSource(
        [sys.executable, "-c", script], timeout_seconds=30, row_limit=10
    )


def test_check_change_scan_ledger_read_names_the_setting_the_recorded_refusal_lacks() -> (
    None
):
    claims = LedgerClaimHolders(_recorded_refusal_source(), NOW)
    with pytest.raises(OSError, match="ledger read") as refused:
        claims.holder("C14")
    text = str(refused.value)
    assert "read-command-exit-1:ProtocolConfigurationError" in text
    assert SETTING in text
    assert all(name in text for name in CREDENTIAL_NAMES)


def test_check_change_scan_ledger_read_names_the_setting_for_the_change_markers_too() -> (
    None
):
    source = LedgerMarkerChangeSource(
        _recorded_refusal_source(),
        [
            ModelChangeMarker(
                kind=EnumChangeKind.HOST_CHANGE,
                row_type="RULING",
                contains_all=("5090",),
            )
        ],
    )
    with pytest.raises(OSError, match="ledger read") as refused:
        source.between(NOW - timedelta(hours=1), NOW)
    assert SETTING in str(refused.value)


def test_check_change_scan_ledger_read_leaves_other_read_errors_as_read() -> None:
    script = "import sys; sys.stdin.read(); sys.exit(7)"
    claims = LedgerClaimHolders(
        CommandLedgerRowSource(
            [sys.executable, "-c", script], timeout_seconds=30, row_limit=10
        ),
        NOW,
    )
    with pytest.raises(OSError, match="ledger read") as refused:
        claims.holder("C14")
    assert str(refused.value) == "ledger read: read-command-exit-7"


def test_check_change_scan_missing_ledger_setting_is_named_not_bare() -> None:
    route = ModelCommandLedgerReadRoute(
        route="command",
        command_env=SETTING,
        timeout_seconds=120,
        row_limit=20000,
    )
    with pytest.raises(LedgerRouteError) as refused:
        build_row_source(route, {})
    text = str(refused.value)
    assert SETTING in text
    assert "ProtocolConfigurationError" not in text
