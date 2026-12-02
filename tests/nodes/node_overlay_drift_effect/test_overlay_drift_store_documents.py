# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The drift read validates each declared overlay's current store document against its document_model.

The case that motivated it: the delegation_check_responders row held a tier the model refuses
(``claude_api``), the store accepted nothing wrong in its own code path, and no read said so until
the hourly probe turned red. Each test judges the real responders model, on both backends.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.models.model_reading import EnumReadingVerdict
from omnimarket.nodes.node_overlay_drift_effect.adapters.store_documents import (
    InMemoryStoreDocuments,
)
from omnimarket.nodes.node_overlay_drift_effect.models.model_overlay_drift import (
    ModelOverlayDriftCommand,
    ModelOverlayDriftResult,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from tests.nodes.node_overlay_drift_effect.overlay_drift_support import World

pytestmark = pytest.mark.unit

BACKENDS = ("memory", "local")
OVERLAY_ID = "delegation_check_responders"
MODEL = (
    "omnimarket.models.overlay_documents.model_delegation_check_responders_overlay"
    ":ModelDelegationCheckRespondersOverlay"
)
GOOD = {
    "schema_version": 1,
    "responders": [
        {"tier": "local", "base_url": "http://127.0.0.1:8000"},
        {"tier": "openrouter"},
        {"tier": "claude"},
    ],
}
#: The row the hourly probe went red on: the last tier named claude_api, which the model refuses.
BAD = {**GOOD, "responders": [*GOOD["responders"][:2], {"tier": "claude_api"}]}


def _run(
    world: World, held: dict[str, dict[str, object]] | None
) -> tuple[ModelOverlayDriftResult, InMemoryLedger]:
    ledger = InMemoryLedger()
    store = InMemoryStoreDocuments({OVERLAY_ID: MODEL}, held)
    result = world.handler(ledger, store=store).handle(
        ModelOverlayDriftCommand(correlation_id="c-1")
    )
    return result, ledger


@pytest.mark.parametrize("backend", BACKENDS)
def test_valid_store_document_is_accepted(backend: str, tmp_path: Path) -> None:
    result, ledger = _run(World(backend, tmp_path), {OVERLAY_ID: GOOD})
    assert result.verdict is EnumReadingVerdict.WORKING
    assert result.counts.checked == 3
    assert result.counts.store_checked == 1
    assert result.counts.accepted == 3
    assert "store_checked=1" in ledger.lines[0]


@pytest.mark.parametrize("backend", BACKENDS)
def test_store_document_the_model_refuses_reads_not_working_naming_field(
    backend: str, tmp_path: Path
) -> None:
    result, ledger = _run(World(backend, tmp_path), {OVERLAY_ID: BAD})
    assert result.verdict is EnumReadingVerdict.NOT_WORKING
    assert result.counts.rejected == 1
    assert [c.overlay_id for c in result.failing] == [f"store_{OVERLAY_ID}"]
    assert "responders.2.tier" in result.failing[0].fields
    assert f"store_{OVERLAY_ID}:rejected" in ledger.lines[0]
    assert "claude_api" not in ledger.lines[0]


@pytest.mark.parametrize("backend", BACKENDS)
def test_declared_overlay_the_store_holds_none_of_reads_not_working(
    backend: str, tmp_path: Path
) -> None:
    result, _ = _run(World(backend, tmp_path), {})
    assert result.verdict is EnumReadingVerdict.NOT_WORKING
    assert result.counts.overlay_missing == 1
    assert result.counts.store_checked == 0


@pytest.mark.parametrize("backend", BACKENDS)
def test_unreadable_store_reads_unknown_never_working(
    backend: str, tmp_path: Path
) -> None:
    result, _ = _run(World(backend, tmp_path), None)
    assert result.verdict is EnumReadingVerdict.UNKNOWN
    assert result.failed
    assert any(r.startswith("store-unreadable") for r in result.reasons)


@pytest.mark.parametrize("backend", BACKENDS)
def test_no_store_leaves_the_home_reading_as_it_was(
    backend: str, tmp_path: Path
) -> None:
    result = (
        World(backend, tmp_path)
        .handler(InMemoryLedger())
        .handle(ModelOverlayDriftCommand(correlation_id="c-1"))
    )
    assert result.verdict is EnumReadingVerdict.WORKING
    assert result.counts.checked == 2
    assert result.counts.store_checked == 0
