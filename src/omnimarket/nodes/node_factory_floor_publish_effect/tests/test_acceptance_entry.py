# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Node-local entry for acceptance check AC4 (-k merged_running).

The tests live under tests/nodes, where the hosted suite runs them. They are imported here, not copied,
so that a pytest run over this node directory selects the same functions.
"""

from tests.nodes.node_factory_floor_effect.test_merged_running_wiring import (
    test_merged_running_is_an_additive_optional_field_of_the_floor_section,
)
from tests.nodes.node_factory_floor_publish_effect.test_merged_running_page import (
    test_merged_running_draws_merged_running_not_running_and_idle_slots_for_the_eastern_day,
    test_merged_running_idle_slots_name_unread_hosts_and_the_table_cap_cause,
    test_merged_running_names_evidence_that_could_not_be_read,
    test_merged_running_panel_is_in_the_page_and_hidden_until_the_record_carries_it,
    test_merged_running_panel_text_is_not_below_twelve_pixels,
    test_merged_running_record_without_the_field_draws_nothing,
    test_merged_running_renders_table_cap_cause_for_each_host_state,
)

__all__ = [
    "test_merged_running_draws_merged_running_not_running_and_idle_slots_for_the_eastern_day",
    "test_merged_running_idle_slots_name_unread_hosts_and_the_table_cap_cause",
    "test_merged_running_is_an_additive_optional_field_of_the_floor_section",
    "test_merged_running_names_evidence_that_could_not_be_read",
    "test_merged_running_panel_is_in_the_page_and_hidden_until_the_record_carries_it",
    "test_merged_running_panel_text_is_not_below_twelve_pixels",
    "test_merged_running_record_without_the_field_draws_nothing",
    "test_merged_running_renders_table_cap_cause_for_each_host_state",
]
