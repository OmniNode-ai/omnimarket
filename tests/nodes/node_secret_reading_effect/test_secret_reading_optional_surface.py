# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A declared-optional surface that matches nothing is named, and does not fail the reading."""

from __future__ import annotations

from omnimarket.models.model_reading import EnumReadingVerdict
from omnimarket.models.model_secret_reading import ModelSecretReadingCommand
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)

from .secret_reading_support import (
    HOST,
    document,
    handler,
    overlay,
    store,
    surfaces,
)

GONE = "runs/*/ledger/ROLLING.md"


def _exposure(*, required: list[str], optional: list[str]) -> dict[str, object]:
    base = document()["exposure"]
    return {**base, "surfaces": required, "optional_surfaces": optional}


def _run(exposure: dict[str, object]):
    ledger = InMemoryLedger()
    h = handler(store(), ledger, surfaces(), overlay(exposure=exposure))
    return h.handle(ModelSecretReadingCommand(correlation_id="c-optional", write=False))


def test_an_optional_surface_that_matches_nothing_is_named_and_does_not_fail() -> None:
    result = _run(_exposure(required=["ledger.md", "lane.log"], optional=[GONE]))
    assert result.verdict is EnumReadingVerdict.WORKING
    assert result.scan is not None
    assert result.scan.unmatched_optional == (GONE,)
    assert result.scan.unreadable == ()


def test_a_required_surface_that_matches_nothing_still_fails_and_is_named() -> None:
    result = _run(_exposure(required=["ledger.md", GONE], optional=[]))
    assert result.verdict is EnumReadingVerdict.NOT_WORKING
    assert result.scan is not None
    assert result.scan.unreadable == (GONE,)
    assert "surface-unreadable-1" in result.reasons


def test_an_optional_surface_that_matches_is_scanned() -> None:
    result = _run(_exposure(required=["ledger.md"], optional=["lane.log"]))
    assert result.scan is not None
    assert result.scan.unmatched_optional == ()
    assert result.scan.surfaces == 3  # ledger, log, planted dummy


def test_the_shipped_default_declares_no_optional_surface() -> None:
    assert overlay().exposure.optional_surfaces == ()
    assert HOST


def _row(exposure: dict[str, object]) -> str:
    ledger = InMemoryLedger()
    h = handler(store(), ledger, surfaces(), overlay(exposure=exposure))
    h.handle(ModelSecretReadingCommand(correlation_id="c-row", write=True))
    return ledger.lines[0]


def test_the_status_row_names_the_pattern_that_matched_nothing() -> None:
    row = _row(_exposure(required=["ledger.md", GONE], optional=[]))
    assert f"| unreadable={GONE} |" in row


def test_the_status_row_names_at_most_five_unreadable_surfaces() -> None:
    gone = [f"runs/{n}/gone.md" for n in range(7)]
    row = _row(_exposure(required=["ledger.md", *gone], optional=[]))
    assert f"| unreadable={','.join(gone[:5])} |" in row
    assert gone[5] not in row


def test_the_status_row_reads_unreadable_none_when_every_surface_reads() -> None:
    row = _row(_exposure(required=["ledger.md", "lane.log"], optional=[]))
    assert "| unreadable=none |" in row
