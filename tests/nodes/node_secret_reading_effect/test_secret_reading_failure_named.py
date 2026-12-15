# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A failed answer is named in the row: the store's reason, and a dummy whose surface was unreadable."""

from __future__ import annotations

import pytest

from omnimarket.models.model_reading import EnumReadingVerdict
from omnimarket.models.model_secret_reading import (
    EnumSecretProbeOutcome,
    ModelResolvedSecret,
    ModelSecretHandle,
    ModelSecretReadingCommand,
)
from omnimarket.models.secret_store.model_secret_store_result import (
    EnumSecretStoreOutcome,
    ModelSecretStoreResult,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from omnimarket.nodes.node_secret_reading_effect.adapters import (
    InMemoryExposureSurfaces,
    InMemorySecretProbeStore,
    resolved_of,
)
from tests.nodes.node_secret_reading_effect.secret_reading_support import (
    DUMMY_SURFACE,
    handler,
    surfaces,
)

pytestmark = pytest.mark.unit

DETAIL = "the bootstrap store has no entry for 'INFISICAL_CLIENT_ID'"


class _MisconfiguredStore(InMemorySecretProbeStore):
    def resolve(self, handle: ModelSecretHandle) -> ModelResolvedSecret:
        return ModelResolvedSecret(
            outcome=EnumSecretProbeOutcome.MISCONFIGURED, detail=DETAIL
        )


def _row(test_handler, ledger: InMemoryLedger) -> str:
    test_handler.handle(ModelSecretReadingCommand(correlation_id="c", write=True))
    return ledger.lines[0]


def test_the_stores_reason_for_a_misconfigured_consumer_rides_the_row() -> None:
    ledger = InMemoryLedger()
    row = _row(handler(_MisconfiguredStore({}), ledger), ledger)
    assert DETAIL in row
    assert "consumer_detail=none" not in row


def test_a_good_reading_names_no_consumer_detail() -> None:
    from tests.nodes.node_secret_reading_effect.secret_reading_support import store

    ledger = InMemoryLedger()
    result = handler(store(), ledger).handle(
        ModelSecretReadingCommand(correlation_id="c", write=True)
    )
    assert result.verdict is EnumReadingVerdict.WORKING
    assert "| consumer_detail=none |" in ledger.lines[0]


def test_the_store_detail_survives_the_probe_conversion() -> None:
    result = ModelSecretStoreResult(
        operation="resolve",
        outcome=EnumSecretStoreOutcome.MISCONFIGURED,
        detail=DETAIL,
    )
    assert resolved_of(result).detail == DETAIL


def test_a_dummy_whose_surface_cannot_be_read_is_unreadable_not_missed() -> None:
    texts = dict(surfaces().texts)
    del texts[DUMMY_SURFACE]
    from tests.nodes.node_secret_reading_effect.secret_reading_support import store

    ledger = InMemoryLedger()
    test_handler = handler(store(), ledger, InMemoryExposureSurfaces(texts))
    result = test_handler.handle(
        ModelSecretReadingCommand(correlation_id="c", write=True)
    )
    assert result.verdict is EnumReadingVerdict.NOT_WORKING
    assert result.scan is not None
    assert result.scan.dummy_surface_unreadable
    assert "| planted_dummy=unreadable |" in ledger.lines[0]


def test_a_dummy_the_scan_read_and_did_not_find_is_still_missed() -> None:
    texts = dict(surfaces().texts)
    texts[DUMMY_SURFACE] = "no marker here\n"
    from tests.nodes.node_secret_reading_effect.secret_reading_support import store

    ledger = InMemoryLedger()
    result = handler(store(), ledger, InMemoryExposureSurfaces(texts)).handle(
        ModelSecretReadingCommand(correlation_id="c", write=True)
    )
    assert result.scan is not None
    assert not result.scan.dummy_surface_unreadable
    assert "| planted_dummy=missed |" in ledger.lines[0]
