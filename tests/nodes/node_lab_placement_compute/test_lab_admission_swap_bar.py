# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Admission refuses a direct pin to a host over its swap bar (OMN-19998).

2026-12-09: h201 paged at swap-in 183 MB/s because placements that named h201 directly skipped the lane
cap the pool applies to its slots. The admission now treats a host over the bar as a failed check, so a pin
to it is dropped (or refused when the brief requires the host), the same as a failed parity dry-run.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from omnimarket.nodes.node_host_pool_alarm_effect.models import SWAP_IN_BOUND_KB_S
from omnimarket.nodes.node_lab_placement_compute.handlers import (
    HandlerLabAdmission,
    load_admission_rules,
)
from omnimarket.nodes.node_lab_placement_compute.models import (
    ModelAdmissionHost,
    ModelAdmissionRequest,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 9, 3, 20, tzinfo=UTC)


def host(name: str, **cells: Any) -> ModelAdmissionHost:
    return ModelAdmissionHost.model_validate(
        {"name": name, "parity": "ok", "lock_probe_read": True, **cells}
    )


def admit(hosts: list[ModelAdmissionHost], **fields: Any) -> Any:
    return HandlerLabAdmission().handle(
        ModelAdmissionRequest(lane="fill-0320", hosts=tuple(hosts), now=NOW, **fields)
    )


def test_swap_bar_equals_the_host_pool_alarm_bound() -> None:
    assert load_admission_rules().max_swap_in_kb_s == SWAP_IN_BOUND_KB_S


def test_swap_bar_drops_a_direct_pin_to_a_paging_host() -> None:
    result = admit(
        [host("h201", swap_in_kb_s=183000.0), host("h202", swap_in_kb_s=100.0)],
        pin="h201",
    )
    assert result.admitted
    assert result.pin is None
    assert result.pin_dropped is not None
    assert "swap-in 183 MB/s" in result.pin_dropped
    assert result.eligible_hosts == ("h202",)


def test_swap_bar_refuses_a_required_pin_to_a_paging_host() -> None:
    result = admit([host("h201", swap_in_kb_s=183000.0)], pin="h201", pin_required=True)
    assert not result.admitted
    assert any(r.check == "swap_bar" and r.subject == "h201" for r in result.refusals)


def test_swap_bar_keeps_a_pin_to_a_clean_host() -> None:
    result = admit([host("h201", swap_in_kb_s=SWAP_IN_BOUND_KB_S)], pin="h201")
    assert result.admitted
    assert result.pin == "h201"


def test_swap_bar_keeps_a_host_the_probe_could_not_read() -> None:
    result = admit([host("h201")], pin="h201")
    assert result.admitted
    assert result.pin == "h201"


def test_swap_bar_holds_a_host_while_the_swap_alarm_is_open() -> None:
    result = admit([host("h201", swap_in_kb_s=0.0, swap_alarm_open=True)], pin="h201")
    assert not result.admitted
    assert "alarm open" in result.hosts[0].reasons[0]
