# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The criterion line replace and remove tests, collected from this node's own path.

They build ticket stand-ins, which the node's purity checks forbid inside a node package,
so they live under tests/nodes and are re-exported here.
"""

from __future__ import annotations

import pytest

from tests.nodes.node_linear_ticket_write_effect.test_criterion_line_replace import (
    test_criterion_line_replace_brings_a_two_label_description_to_one_per_line,
    test_criterion_line_replace_cli_verbs_send_the_lines_without_a_file_ending,
    test_criterion_line_replace_dry_run_writes_nothing,
    test_criterion_line_replace_refuses_a_line_that_is_not_the_exact_text,
    test_criterion_line_replace_refuses_a_replacement_that_repeats_a_label,
    test_criterion_line_replace_refuses_another_principals_ticket,
    test_criterion_line_replace_rejects_a_malformed_request,
    test_criterion_line_replace_remove_drops_only_the_named_line,
    test_criterion_line_replace_remove_of_identical_twins_keeps_one,
    test_criterion_line_replace_retry_after_the_write_reports_unchanged,
)

pytestmark = pytest.mark.unit

__all__ = [
    "test_criterion_line_replace_brings_a_two_label_description_to_one_per_line",
    "test_criterion_line_replace_cli_verbs_send_the_lines_without_a_file_ending",
    "test_criterion_line_replace_dry_run_writes_nothing",
    "test_criterion_line_replace_refuses_a_line_that_is_not_the_exact_text",
    "test_criterion_line_replace_refuses_a_replacement_that_repeats_a_label",
    "test_criterion_line_replace_refuses_another_principals_ticket",
    "test_criterion_line_replace_rejects_a_malformed_request",
    "test_criterion_line_replace_remove_drops_only_the_named_line",
    "test_criterion_line_replace_remove_of_identical_twins_keeps_one",
    "test_criterion_line_replace_retry_after_the_write_reports_unchanged",
]
