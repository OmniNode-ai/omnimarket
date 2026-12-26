# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Node-local entry for acceptance check AC2 (-k deployed).

The tests live under tests/nodes, where the hosted suite runs them. They are imported here, not copied,
so that a pytest run over this node directory selects the same functions.
"""

from tests.nodes.node_merged_running_count_effect.test_deployed_receipts import (
    test_deployed_fail_receipt_is_no_evidence,
    test_deployed_receipt_moves_running_by_exactly_one,
    test_deployed_receipt_of_another_lane_is_no_evidence,
    test_deployed_source_is_built_from_the_contract_and_the_overlay,
    test_deployed_source_not_configured_is_unread_not_zero,
    test_deployed_source_refuses_a_non_http_address,
    test_deployed_source_without_its_overlay_names_the_overlay,
    test_deployed_unread_names_its_cause_and_keeps_the_rest_of_the_count,
)

__all__ = [
    "test_deployed_fail_receipt_is_no_evidence",
    "test_deployed_receipt_moves_running_by_exactly_one",
    "test_deployed_receipt_of_another_lane_is_no_evidence",
    "test_deployed_source_is_built_from_the_contract_and_the_overlay",
    "test_deployed_source_not_configured_is_unread_not_zero",
    "test_deployed_source_refuses_a_non_http_address",
    "test_deployed_source_without_its_overlay_names_the_overlay",
    "test_deployed_unread_names_its_cause_and_keeps_the_rest_of_the_count",
]
