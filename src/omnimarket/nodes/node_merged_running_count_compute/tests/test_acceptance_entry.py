# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Node-local entry for acceptance check AC1 (-k handoff) and AC3 (-k idle).

The tests live under tests/nodes, where the hosted suite runs them. They are imported here, not copied,
so that a pytest run over this node directory selects the same functions.
"""

from tests.nodes.node_merged_running_count_compute.test_handler_merged_running_count import (
    test_handoff_armed_and_queued_states_never_count,
    test_idle_slots_are_slots_minus_live_lane_slots_for_every_declared_host,
    test_idle_slots_carry_the_source_and_cause_the_reader_named,
    test_idle_unread_host_reads_unread_not_zero_and_adds_nothing_to_the_total,
)

__all__ = [
    "test_handoff_armed_and_queued_states_never_count",
    "test_idle_slots_are_slots_minus_live_lane_slots_for_every_declared_host",
    "test_idle_slots_carry_the_source_and_cause_the_reader_named",
    "test_idle_unread_host_reads_unread_not_zero_and_adds_nothing_to_the_total",
]
