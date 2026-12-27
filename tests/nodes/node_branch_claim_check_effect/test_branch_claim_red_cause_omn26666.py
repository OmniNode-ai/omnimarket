# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A red branch-claim check names why it did not run, through the real handler and loader call."""

import subprocess

import pytest

from omnimarket.handlers.ledger_rows_via_node import read_ledger_rows_via_node
from omnimarket.nodes.node_branch_claim_check_effect.handlers.ledger_witness_reader import (
    BusLedgerWitness,
)
from tests.test_omn20708_branch_claim_check_handler import Poster, handler, request
from tests.test_omn20708_branch_claim_resolution import NOW, POLICY

pytestmark = pytest.mark.unit

# The shape the loader printed on the three red heads: a traceback ending in the cause.
_TRACEBACK = (
    "Traceback (most recent call last):\n"
    + '  File "handler_overlay_store.py", line 387, in load_structured_overlay\n' * 12
    + "    raise NodeOverlayNotFoundError(message)\n"
    "omnimarket.handlers.overlay_store.overlay_errors.NodeOverlayNotFoundError: "
    "node_ledger_rows_loader_effect: the overlay file is not configured\n"
)


def _decide(stderr: str):
    def runner(argv, timeout_s):
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr=stderr)

    witness = BusLedgerWitness(
        POLICY.parity_witness,
        since=NOW,
        now=NOW,
        rows_reader=lambda reader, hours: read_ledger_rows_via_node(
            reader, hours, runner=runner
        ),
    )
    poster = Poster()
    result = handler(witness=witness, poster=poster).handle(request())
    return result, poster.posts[0]


def test_branch_claim_red_cause_is_named_in_the_check_title():
    result, post = _decide(_TRACEBACK)
    assert result.outcome.value == "did-not-run"
    assert result.conclusion == "failure"
    assert "NodeOverlayNotFoundError" in post["title"]
    assert "node_ledger_rows_loader_effect" in post["summary"]


def test_branch_claim_red_cause_without_an_exception_line_is_unchanged():
    result, _ = _decide("loader stopped")
    assert result.conclusion == "failure"
    assert result.cause == (
        "parity witness unreadable: LedgerRowsUnreadableError: the rows loader "
        "exited 1 for reader branch-claim-check: loader stopped; the check did not decide"
    )
