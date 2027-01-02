# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One declared node the served manifest does not carry must not silence the lag of the others (OMN-25018).

A node can leave the served manifest while it stays declared, for example when its consumer moves to a process of
its own. The run cannot name that node's groups, so it never reads OK; every other declared node is still read
and can still alarm.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm import (
    EnumBrokerLagOutcome,
)
from omnimarket.nodes.node_lab_alarm.overlay import ModelDeclaredNode
from tests.nodes.node_lab_alarm.test_lab_alarm_chain_events import (
    _TOPICS,
    _chain,
    _flat,
    _group,
    _handler,
    _overlay,
)

pytestmark = pytest.mark.unit

_GROWING = _group("1.2.0", _TOPICS[0])
_ABSENT = ("examplepkg", "projection_moved_away")


def _handler_with_absent_node(lags: dict[str, int], previous: dict[str, int]):
    handler, _lag, samples = _handler(lags, previous)
    overlay = _overlay()
    declared = [
        *overlay.groups.nodes,
        ModelDeclaredNode(package=_ABSENT[0], node=_ABSENT[1]),
    ]
    handler._overlay = overlay.model_copy(
        update={"groups": overlay.groups.model_copy(update={"nodes": declared})}
    )
    return handler, samples


def test_growth_still_alarms_while_another_declared_node_is_absent() -> None:
    lags = _flat(5)
    lags[_GROWING] = 9
    handler, samples = _handler_with_absent_node(lags, _flat(5))

    result, _events = _chain(handler)

    assert result.outcome is EnumBrokerLagOutcome.ALARM
    assert result.alarms == (f"{_GROWING}: lag grew 5->9",)
    assert any("/".join(_ABSENT) in reason for reason in result.reasons)
    assert samples.sample == lags


def test_no_growth_with_an_absent_node_is_indeterminate_never_ok() -> None:
    handler, _samples = _handler_with_absent_node(_flat(5), _flat(5))

    result, _events = _chain(handler)

    assert result.outcome is EnumBrokerLagOutcome.INDETERMINATE
    assert result.declared_groups == tuple(sorted(_flat()))
    assert [r.lag for r in result.readings] == [5, 5]
    assert "/".join(_ABSENT) in result.failure
