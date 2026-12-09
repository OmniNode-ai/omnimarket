# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tick's route is not under the dispatch ceilings (OMN-24944).

The register's ``MAX_*`` ceilings keep a dispatched read under the facts effect's 30000 ms
``descriptor.timeout_ms``; the host unit's tick is not dispatched, so its ledger-reader rows may read for 90 s,
and an absent total means no whole-read budget. Control: the dispatch route still refuses the same document.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_ruling_register_effect.models import (
    ModelRulingRoute,
    ModelRulingTickRoute,
)

pytestmark = pytest.mark.unit


def document(**changes: object) -> dict[str, object]:
    fields: dict[str, object] = {
        "kind": "command",
        "timeout_seconds": 90,
        "remote_argv_prefix": ["ssh", "{target}"],
        "local_hosts": ["local"],
        "host_targets": {},
        "journal_env": "ONEX_RULING_REGISTER_JOURNAL",
    }
    fields.update(changes)
    return fields


def test_the_tick_route_takes_a_90_second_read_and_no_total() -> None:
    route = ModelRulingTickRoute.model_validate(document())
    assert route.timeout_seconds == 90
    assert route.total_timeout_seconds is None


def test_the_dispatch_route_still_refuses_the_same_document() -> None:
    with pytest.raises(ValidationError):
        ModelRulingRoute.model_validate(document())
    with pytest.raises(ValidationError):
        ModelRulingRoute.model_validate(document(timeout_seconds=26))


def test_a_tick_route_total_under_its_read_timeout_is_refused() -> None:
    with pytest.raises(ValidationError, match="exceeds the register's total"):
        ModelRulingTickRoute.model_validate(
            document(timeout_seconds=90, total_timeout_seconds=60)
        )
