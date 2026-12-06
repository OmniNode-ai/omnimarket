# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelRulingRoute reads the deployed overlay's total_timeout_seconds key (OMN-26984)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_ruling_register_effect.models.model_ruling_register_effect import (
    ModelRulingRoute,
)

pytestmark = pytest.mark.unit

_ROUTE = {
    "kind": "command",
    "timeout_seconds": 25,
    "remote_argv_prefix": ["ssh", "{target}"],
    "local_hosts": ["local"],
    "host_targets": {"host-a": "192.0.2.10"},
    "journal_env": "ONEX_RULING_REGISTER_JOURNAL",
}


def test_the_route_reads_total_timeout_seconds() -> None:
    assert (
        ModelRulingRoute(**_ROUTE, total_timeout_seconds=25).total_timeout_seconds == 25
    )


def test_the_route_without_it_still_loads() -> None:
    assert ModelRulingRoute(**_ROUTE).total_timeout_seconds is None


def test_a_zero_total_timeout_is_refused() -> None:
    with pytest.raises(ValidationError):
        ModelRulingRoute(**_ROUTE, total_timeout_seconds=0)
