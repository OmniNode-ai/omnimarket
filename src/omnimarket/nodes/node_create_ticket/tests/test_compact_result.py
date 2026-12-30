# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The compact-result and assignee-refusal tests, collected from this node's own path.

They build ticket stand-ins, which the node's purity checks forbid inside a node package,
so they live under tests/nodes/node_create_ticket and are re-exported here; the ticket's
falsifier commands run pytest over this directory.
"""

from __future__ import annotations

import pytest

from tests.nodes.node_create_ticket.test_compact_result import (
    test_assignee_comment_admitted_on_a_ticket_assigned_to_someone_else,
    test_assignee_matching_principal_and_unassigned_are_admitted,
    test_assignee_refusal_append_and_transition_to_another_principals_ticket,
    test_assignee_refusal_applies_when_no_principal_is_named,
    test_compact_result_append_criteria_has_hashes_and_added_lines_not_the_body,
    test_compact_result_comment_and_transition_and_list_open_echo_no_description,
    test_compact_result_transition_has_no_description_and_ok,
    test_read_returns_description_when_asked_and_no_other_operation_echoes_it,
)

pytestmark = pytest.mark.unit

__all__ = [
    "test_assignee_comment_admitted_on_a_ticket_assigned_to_someone_else",
    "test_assignee_matching_principal_and_unassigned_are_admitted",
    "test_assignee_refusal_append_and_transition_to_another_principals_ticket",
    "test_assignee_refusal_applies_when_no_principal_is_named",
    "test_compact_result_append_criteria_has_hashes_and_added_lines_not_the_body",
    "test_compact_result_comment_and_transition_and_list_open_echo_no_description",
    "test_compact_result_transition_has_no_description_and_ok",
    "test_read_returns_description_when_asked_and_no_other_operation_echoes_it",
]
